"""Mojing 本地 ONNX 轻量句向量语义路由器(Layer 1 向量编码 + 线性分类头 + 双阈值灰区 Fail-Open)。

使用 'fastembed' 加载量化 ONNX 多语言小句向量模型 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
('threads=4'，384 维，纯 CPU 单句编码耗时 ~6–10ms)，在首次懒加载时对高纯度四路意图锚点库 'ANCHOR_BANK'
编码并拟合轻量 L2 正则化逻辑回归线性头，单轮推理仅执行一次 ONNX 编码与纯 NumPy 'W @ x + b' Softmax 矩阵运算：
- 若命中高置信度单意图('top1_prob >= prob_threshold' 且 'top1_prob - top2_prob >= margin_threshold')，直接走对应快路径('chat' / 'knowledge' / 'action' / 'hard')；
- 若落入语义模糊、跨类双意图或低于置信度阈值的“灰区(Gray Zone)”，严格执行 Fail-Open 兜底至全工具 'hard' 主循环；
- 若模型加载或编码发生异常，记录明确错误日志并在返回值中附带 'error' 字段，同时安全 Fail-Open 至 'hard'。
"""

from __future__ import annotations

import asyncio
import os
import re
import threading
import time
import weakref
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import numpy as np
from loguru import logger

from Mojing.infra.llm_obs import observe_embed_fallback


# 三档意图名称常量(与 router.py 中的 RouteLane.value 严格一致)
LANE_CHAT = "chat"         # Mini 档：纯寒暄、礼貌短应答（0 工具）
LANE_STANDARD = "standard" # Lite 档：日常 80%+ 问答、单跳/常规工具调用（完整工具池 + Prefix Cache）
LANE_HARD = "hard"         # Pro 档：多跳重推理、报告/日记生成、复杂多意图（Pro + Prefix Cache）
VALID_LANES: tuple[str, ...] = (LANE_CHAT, LANE_STANDARD, LANE_HARD)

# 默认模型与 CPU 并发线程配置
DEFAULT_SEMANTIC_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DEFAULT_ONNX_THREADS = 4

# 线性分类头超参(基于 384 维 L2 单位向量做 L2 正则化多分类；C=24.0 适配单位球面句向量几何特征)
LINEAR_HEAD_C = 24.0
LINEAR_HEAD_MAX_ITER = 500
LINEAR_HEAD_SEED = 42

# 双阈值灰区 Fail-Open 默认门控阈值
DEFAULT_PROB_THRESHOLD = 0.65
DEFAULT_MARGIN_THRESHOLD = 0.18

# 单轮编码输入文本最大截断长度(防止恶意万字长文本阻塞 ONNX 分词与推理)
MAX_ROUTER_TEXT_CHARS = 512


@dataclass(frozen=True, slots=True)
class SemanticRouteResult:
    """Layer 1 语义路由单次判定结果与可观测遥测载荷。"""

    lane: str
    source: str  # l1_semantic | l1_gray_standard | l1_gray_fail_open | l1_error_fail_open
    top1_lane: str
    top1_prob: float
    top2_lane: str
    top2_prob: float
    margin: float
    probs: dict[str, float]
    latency_ms: float
    error: str | None = None


def normalize_router_text(text: str) -> str:
    """规范化路由文本，用于零数据泄漏校验与一致的轻量清洗。"""
    lowered = (text or "").strip().lower()
    return re.sub(r"[\s，。！？~、,.!?:;；：'\"“”‘’（）()\[\]【】]+", "", lowered)


# 高纯度三档意图锚点库(Mini / Lite / Pro)
ANCHOR_BANK: dict[str, tuple[str, ...]] = {
    LANE_CHAT: (
        # 中英文日常问候与应答（不含业务请求）
        "在不在呀",
        "你在吗",
        "你在吗呀",
        "魔镜在吗",
        "哈喽你好啊",
        "哈喽晚上好",
        "下午好呀",
        "早安新的一天",
        "晚上好呀小魔镜",
        "hello nice to meet you",
        "good morning",
        "hi there",
        # 致谢与告别
        "感谢你的帮助哦",
        "非常感谢你的贴心帮忙",
        "太感谢了辛苦你",
        "多谢解答",
        "thanks a lot",
        "thank you so much",
        "先不打扰你啦晚安好梦",
        "我先去休息了明天见",
        "拜拜再见",
        "bye bye",
        "先退下吧休息去",
        "退下休息吧",
        # 纯情绪表达与闲聊
        "今天心情超开心",
        "最近好累想躺平",
        "你说话真温柔好喜欢你",
        "哈哈哈哈你也太逗了",
        "真棒点赞",
        "陪我随便唠两句吧",
        "没啥事就喊你一声",
    ),
    LANE_STANDARD: (
        # 1. 护肤柜查询、盘点与增删改（单跳/常规工具）
        "我都有什么护肤品",
        "我的化妆柜里有什么东西",
        "手边能擦脸的有哪些",
        "看看我现在在用的精华和面霜",
        "把这瓶保湿霜帮我记进护肤柜",
        "帮我把柜子里的旧防晒删掉",
        "我前天买的面霜是不是存进去了",
        "帮我查下某款产品的温和度或成分",
        # 2. 日常天气、追问与结合天气/手边产品推荐
        "今天天气怎么样",
        "北京天气如何",
        "明天冷不冷下不下雨",
        "后天呢",
        "大后天呢",
        "我这边呢",
        "这里呢情况如何",
        "我这边天气如何",
        "我所在地的天气如何",
        "本地今天多少度",
        "你推荐我今天用什么护肤",
        "今天用什么合适",
        "明天出门早上怎么搭护肤流程",
        "外面紫外线强吗要不要补防晒",
        # 3. 通用护肤与参数科普
        "烟酰胺和维生素C能一起用吗",
        "早C晚A怎么建立耐受不容易泛红",
        "孕妇防晒应该注意避开哪些成分",
        "刷完泥膜后浮出来的白头怎么处理",
        "补光灯最高亮度和色温参数是多少",
        "熬夜脸暗黄平时怎么护理提亮",
        # 4. 硬件指令（开灯/关灯/亮度/色温/音量/电量查询/拍照）
        "开下灯",
        "把灯开一下",
        "关掉灯",
        "帮我打开镜前补光灯",
        "关掉化妆灯",
        "光线太暗了调亮一点",
        "色温切到暖黄光模式",
        "开启护肤光模式",
        "把语音声音调小一点",
        "喇叭先静音不要出声",
        "魔镜现在还有多少电联网正常吗",
        "帮我拍张照片",
        # 5. 定时提醒、任务进度查询与显式记忆读写
        "今晚十点提醒我敷补水面膜",
        "帮我定个明早七点半的防晒闹钟",
        "取消刚才设置的敷面膜提醒",
        "查看我有哪些定时提醒任务",
        "报告生成好了没",
        "皮肤分析报告出结果了吗",
        "任务处理到哪一步了",
        "我的深度报告跑完做好了吗",
        "肌肤日记现在生成到哪一步了",
        "早上好请帮我把面霜存进柜子",
        "你好顺便帮我查一下保湿霜",
        "帮我记住我对高浓度酒精和香精过敏",
        "我上次跟你说我讨厌什么质地来着",
        "以前用什么面霜过敏过你记得吗",
    ),
    LANE_HARD: (
        # 1. 深度报告与肌肤日记生成工作流（多步骤重编排）
        "帮我全面生成一份今天最新的深度皮肤分析报告",
        "开启全面测肤评估并生成个人护肤秘典深度报告",
        "请立刻为我生成今天的个人肌肤日记并同步档案",
        "根据我上传的自拍照片重新生成详细肤质诊断与深度报告",
        # 2. 跨周期对比与多源复合分析（图片证据+历史趋势+天气+库存+红线）
        "对比我近两个月拍的所有皮肤照片评估水油和痘印变化曲线",
        "结合我过去一个月的肤况记录、气候变化与红线偏好重新规划全套方案",
        "把我的历史过敏体检档案、当前库存所有美白和抗老精华做全面成分冲突排查并重排周期表",
        "我最近经常熬夜长闭口又两颊脱皮刺痛泛红，请综合过往肌肤日记与现有护肤品深度诊断并给出一周修复周期计划",
        # 3. 显式多域并发复合请求
        "把灯调成暖光再帮我查柜子里的精华成分冲突然后顺便定个明早提醒",
        "帮我拍张照评估现在的痘痘再结合上个月对比图生成深度护肤分析报告",
        "分析刚才回传的照片结果并结合我之前的长期禁忌做一次完整的护肤方案大改版",
        "帮我先查历史照片证据再对照当前护肤柜把整套早晚抗衰修护流程彻底重构一下",
    ),
}


def _softmax(logits: np.ndarray) -> np.ndarray:
    """数值稳定的单向量 Softmax。"""
    shifted = logits - np.max(logits)
    exp_vals = np.exp(shifted)
    return exp_vals / np.sum(exp_vals)


class LocalSemanticRouter:
    """线程安全的本地 ONNX 句向量 + 线性分类头意图路由器。"""

    def __init__(
        self,
        model_name: str = DEFAULT_SEMANTIC_MODEL,
        threads: int = DEFAULT_ONNX_THREADS,
        prob_threshold: float = DEFAULT_PROB_THRESHOLD,
        margin_threshold: float = DEFAULT_MARGIN_THRESHOLD,
        anchor_bank: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self.model_name = model_name
        self.threads = threads
        self.prob_threshold = prob_threshold
        self.margin_threshold = margin_threshold
        self._anchor_bank = anchor_bank or ANCHOR_BANK

        self._lock = threading.Lock()
        self._initialized = False
        self._embedder: Any = None
        self._classes: tuple[str, ...] = ()
        self._weights: np.ndarray | None = None
        self._bias: np.ndarray | None = None
        self._warmup_ms: float = 0.0
        self._anchor_count: int = 0
        self._vec_cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self._vec_cache_lock = threading.Lock()
        self._vec_cache_maxsize = 256

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    @property
    def warmup_ms(self) -> float:
        return self._warmup_ms

    @property
    def anchor_count(self) -> int:
        return self._anchor_count

    def ensure_initialized(self) -> dict[str, Any]:
        """线程安全的懒加载(仅执行一次 ONNX 初始化与锚点线性头拟合)。"""
        if self._initialized:
            return {
                "model": self.model_name,
                "threads": self.threads,
                "warmup_ms": self._warmup_ms,
                "anchor_count": self._anchor_count,
                "cached": True,
            }

        with self._lock:
            if self._initialized:
                return {
                    "model": self.model_name,
                    "threads": self.threads,
                    "warmup_ms": self._warmup_ms,
                    "anchor_count": self._anchor_count,
                    "cached": True,
                }

            t0 = time.perf_counter()
            from fastembed import TextEmbedding
            from sklearn.linear_model import LogisticRegression

            embedder = TextEmbedding(model_name=self.model_name, threads=self.threads)

            texts: list[str] = []
            labels: list[str] = []
            for lane in VALID_LANES:
                for sample in self._anchor_bank.get(lane, ()):
                    cleaned = sample.strip()
                    if cleaned:
                        texts.append(cleaned)
                        labels.append(lane)

            if len(set(labels)) != len(VALID_LANES):
                raise ValueError(
                    f"ANCHOR_BANK 必须完整覆盖三档意图 {VALID_LANES}，当前仅包含 {sorted(set(labels))}"
                )

            anchor_mat = np.asarray(list(embedder.embed(texts)), dtype=np.float32)
            norms = np.linalg.norm(anchor_mat, axis=1, keepdims=True)
            anchor_mat = anchor_mat / np.maximum(norms, 1e-12)

            clf = LogisticRegression(
                C=LINEAR_HEAD_C,
                max_iter=LINEAR_HEAD_MAX_ITER,
                random_state=LINEAR_HEAD_SEED,
            )
            clf.fit(anchor_mat, labels)

            # 提取分类头参数缓存为纯 NumPy 数组，推理阶段完全脱离 sklearn 开销
            self._embedder = embedder
            self._classes = tuple(str(c) for c in clf.classes_)
            self._weights = np.asarray(clf.coef_, dtype=np.float32)
            self._bias = np.asarray(clf.intercept_, dtype=np.float32)
            self._anchor_count = len(texts)
            self._warmup_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._initialized = True

            logger.info(
                "🧠 本地语义路由器就绪 model={} threads={} anchors={} classes={} warmup_ms={}",
                self.model_name,
                self.threads,
                self._anchor_count,
                list(self._classes),
                self._warmup_ms,
            )
            return {
                "model": self.model_name,
                "threads": self.threads,
                "warmup_ms": self._warmup_ms,
                "anchor_count": self._anchor_count,
                "cached": False,
            }

    def _encode_single(self, text: str) -> np.ndarray:
        """编码单条用户输入并做 L2 单位向量归一化；带线程安全有界 LRU 复用路由句向量。"""
        with self._vec_cache_lock:
            cached = self._vec_cache.get(text)
            if cached is not None:
                self._vec_cache.move_to_end(text)
                return cached

        raw = next(self._embedder.embed([text]))
        vec = np.asarray(raw, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-12:
            vec = vec / norm

        with self._vec_cache_lock:
            self._vec_cache[text] = vec
            self._vec_cache.move_to_end(text)
            while len(self._vec_cache) > self._vec_cache_maxsize:
                self._vec_cache.popitem(last=False)
        return vec

    def get_cached_embedding(self, text: str) -> np.ndarray | None:
        """快速读取热路径 LRU 句向量缓存(命中时零线程切换开销)。"""
        truncated = (text or "").strip()[:MAX_ROUTER_TEXT_CHARS]
        if not truncated:
            return None
        with self._vec_cache_lock:
            cached = self._vec_cache.get(truncated)
            if cached is not None:
                self._vec_cache.move_to_end(truncated)
            return cached

    def encode_text(self, text: str) -> np.ndarray | None:
        """暴露只读 384 维归一化句向量编码(优先命中路由阶段已算好的 LRU 缓存)。"""
        truncated = (text or "").strip()[:MAX_ROUTER_TEXT_CHARS]
        if not truncated:
            return None
        try:
            self.ensure_initialized()
            return self._encode_single(truncated)
        except Exception as exc:
            logger.warning(
                "LocalSemanticRouter.encode_text failed ({}: {}), falling back to lexical only",
                type(exc).__name__,
                exc,
            )
            return None

    def predict(
        self,
        text: str,
        *,
        blocked_lanes: frozenset[str] = frozenset(),
        prob_threshold: float | None = None,
        margin_threshold: float | None = None,
    ) -> SemanticRouteResult:
        """对单轮用户输入执行 Layer 1 语义打分与双阈值灰区 Fail-Open 决策。"""
        t0 = time.perf_counter()
        p_abs = self.prob_threshold if prob_threshold is None else prob_threshold
        p_margin = self.margin_threshold if margin_threshold is None else margin_threshold
        truncated = (text or "").strip()[:MAX_ROUTER_TEXT_CHARS]

        try:
            self.ensure_initialized()
            vec = self._encode_single(truncated)
            logits = self._weights @ vec + self._bias
            raw_probs = _softmax(logits)

            probs: dict[str, float] = {
                cls_name: float(prob) for cls_name, prob in zip(self._classes, raw_probs)
            }
            if blocked_lanes:
                for blocked in blocked_lanes:
                    if blocked in probs:
                        probs[blocked] = 0.0
                total = sum(probs.values())
                if total <= 1e-9:
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    logger.warning("语义路由所有候选通道均被屏蔽，Fail-Open 至 HARD: blocked={}", blocked_lanes)
                    return SemanticRouteResult(
                        lane=LANE_HARD,
                        source="l1_error_fail_open",
                        top1_lane=LANE_HARD,
                        top1_prob=0.0,
                        top2_lane=LANE_HARD,
                        top2_prob=0.0,
                        margin=0.0,
                        probs=probs,
                        latency_ms=round(elapsed_ms, 3),
                        error=f"All candidate lanes blocked: {sorted(blocked_lanes)}",
                    )
                probs = {k: v / total for k, v in probs.items()}

            ranked = sorted(probs.items(), key=lambda kv: kv[1], reverse=True)
            top1_lane, top1_prob = ranked[0]
            top2_lane, top2_prob = ranked[1] if len(ranked) > 1 else (top1_lane, 0.0)
            margin = top1_prob - top2_prob
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            # 安全门控：最高分是 HARD 直接归 HARD；其余快路径必须同时越过绝对置信度与分差双阈值
            if top1_lane == LANE_HARD:
                return SemanticRouteResult(
                    lane=LANE_HARD,
                    source="l1_semantic",
                    top1_lane=top1_lane,
                    top1_prob=round(top1_prob, 4),
                    top2_lane=top2_lane,
                    top2_prob=round(top2_prob, 4),
                    margin=round(margin, 4),
                    probs={k: round(v, 4) for k, v in probs.items()},
                    latency_ms=round(elapsed_ms, 3),
                )

            if top1_prob >= p_abs and margin >= p_margin:
                return SemanticRouteResult(
                    lane=top1_lane,
                    source="l1_semantic",
                    top1_lane=top1_lane,
                    top1_prob=round(top1_prob, 4),
                    top2_lane=top2_lane,
                    top2_prob=round(top2_prob, 4),
                    margin=round(margin, 4),
                    probs={k: round(v, 4) for k, v in probs.items()},
                    latency_ms=round(elapsed_ms, 3),
                )

            gray_lane = (
                LANE_STANDARD
                if {top1_lane, top2_lane} <= {LANE_CHAT, LANE_STANDARD}
                else LANE_HARD
            )
            gray_source = (
                "l1_gray_standard"
                if gray_lane == LANE_STANDARD
                else "l1_gray_fail_open"
            )
            return SemanticRouteResult(
                lane=gray_lane,
                source=gray_source,
                top1_lane=top1_lane,
                top1_prob=round(top1_prob, 4),
                top2_lane=top2_lane,
                top2_prob=round(top2_prob, 4),
                margin=round(margin, 4),
                probs={k: round(v, 4) for k, v in probs.items()},
                latency_ms=round(elapsed_ms, 3),
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.error("语义路由器异常，执行 Fail-Open 回退 HARD: {}", err_msg)
            return SemanticRouteResult(
                lane=LANE_HARD,
                source="l1_error_fail_open",
                top1_lane=LANE_HARD,
                top1_prob=0.0,
                top2_lane=LANE_HARD,
                top2_prob=0.0,
                margin=0.0,
                probs={lane: (1.0 if lane == LANE_HARD else 0.0) for lane in VALID_LANES},
                latency_ms=round(elapsed_ms, 3),
                error=err_msg,
            )


_GLOBAL_ROUTER_LOCK = threading.Lock()
_GLOBAL_SEMANTIC_ROUTER: LocalSemanticRouter | None = None


def get_semantic_router() -> LocalSemanticRouter:
    """获取进程级全局共享的 'LocalSemanticRouter' 单例。"""
    global _GLOBAL_SEMANTIC_ROUTER
    if _GLOBAL_SEMANTIC_ROUTER is not None:
        return _GLOBAL_SEMANTIC_ROUTER

    with _GLOBAL_ROUTER_LOCK:
        if _GLOBAL_SEMANTIC_ROUTER is None:
            model_name = (
                os.getenv("MOJING_SEMANTIC_ROUTER_MODEL", DEFAULT_SEMANTIC_MODEL).strip()
                or DEFAULT_SEMANTIC_MODEL
            )
            raw_threads = os.getenv("MOJING_SEMANTIC_ROUTER_THREADS", "").strip()
            try:
                threads = int(raw_threads) if raw_threads else DEFAULT_ONNX_THREADS
            except ValueError:
                logger.warning(
                    "非法 MOJING_SEMANTIC_ROUTER_THREADS={}，回退默认 {}",
                    raw_threads,
                    DEFAULT_ONNX_THREADS,
                )
                threads = DEFAULT_ONNX_THREADS
            _GLOBAL_SEMANTIC_ROUTER = LocalSemanticRouter(
                model_name=model_name,
                threads=max(1, threads),
            )
    return _GLOBAL_SEMANTIC_ROUTER


def warmup_semantic_router() -> dict[str, Any]:
    """显式预热全局语义路由器(可在 FastAPI lifespan 或压测脚本前调用)。"""
    router = get_semantic_router()
    return router.ensure_initialized()


def reset_semantic_router_for_tests() -> None:
    """重置全局语义路由器单例，供单元与故障注入测试隔离状态使用。"""
    global _GLOBAL_SEMANTIC_ROUTER
    with _GLOBAL_ROUTER_LOCK:
        _GLOBAL_SEMANTIC_ROUTER = None


def encode_semantic_text(text: str) -> np.ndarray | None:
    """获取进程共享 ONNX MiniLM 的归一化 384 维句向量(同轮命中路由 LRU 时零推理开销)。"""
    return get_semantic_router().encode_text(text)


_EMBED_RUNTIME_LOCK = threading.Lock()
_EMBED_EXECUTOR: ThreadPoolExecutor | None = None
_EMBED_EXECUTOR_WORKERS: int = 0
_EMBED_SEMAPHORES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, tuple[int, asyncio.Semaphore]
] = weakref.WeakKeyDictionary()
_EMBED_HTTP_CLIENT: Any | None = None


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("Invalid integer {}={}, falling back to {}", name, raw, default)
        return default


def _env_float(name: str, default: float, *, minimum: float = 0.005) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        logger.warning("Invalid float {}={}, falling back to {}", name, raw, default)
        return default


def _get_embed_executor() -> ThreadPoolExecutor:
    global _EMBED_EXECUTOR, _EMBED_EXECUTOR_WORKERS
    workers = _env_int("MOJING_EMBED_MAX_WORKERS", 2, minimum=1)
    with _EMBED_RUNTIME_LOCK:
        if _EMBED_EXECUTOR is None or _EMBED_EXECUTOR_WORKERS != workers:
            if _EMBED_EXECUTOR is not None:
                _EMBED_EXECUTOR.shutdown(wait=False)
            _EMBED_EXECUTOR = ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix="mojing-onnx-embed"
            )
            _EMBED_EXECUTOR_WORKERS = workers
        return _EMBED_EXECUTOR


def _get_embed_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    limit = _env_int("MOJING_EMBED_MAX_CONCURRENCY", 4, minimum=1)
    cached = _EMBED_SEMAPHORES.get(loop)
    if cached is not None and cached[0] == limit:
        return cached[1]
    sem = asyncio.Semaphore(limit)
    _EMBED_SEMAPHORES[loop] = (limit, sem)
    return sem


def _get_embed_http_client():
    global _EMBED_HTTP_CLIENT
    with _EMBED_RUNTIME_LOCK:
        if _EMBED_HTTP_CLIENT is None:
            import httpx

            timeout_s = _env_float("MOJING_SEMANTIC_EMBED_TIMEOUT_S", 0.5, minimum=0.05)
            _EMBED_HTTP_CLIENT = httpx.AsyncClient(timeout=timeout_s, trust_env=False)
        return _EMBED_HTTP_CLIENT


def reset_async_embed_runtime_for_tests() -> None:
    """重置异步编码线程池、信号量与 HTTP 客户端状态(仅供单元测试隔离使用)。"""
    global _EMBED_EXECUTOR, _EMBED_EXECUTOR_WORKERS, _EMBED_HTTP_CLIENT
    with _EMBED_RUNTIME_LOCK:
        if _EMBED_EXECUTOR is not None:
            _EMBED_EXECUTOR.shutdown(wait=False)
            _EMBED_EXECUTOR = None
            _EMBED_EXECUTOR_WORKERS = 0
        _EMBED_SEMAPHORES.clear()
        _EMBED_HTTP_CLIENT = None


async def _encode_remote_http(text: str, *, api_url: str, timeout_s: float) -> np.ndarray | None:
    headers: dict[str, str] = {}
    api_key = os.getenv("MOJING_SEMANTIC_EMBED_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    client = _get_embed_http_client()
    resp = await client.post(
        api_url,
        json={"input": text, "texts": [text]},
        headers=headers,
        timeout=timeout_s,
    )
    resp.raise_for_status()
    payload = resp.json()
    raw_vec = None
    if isinstance(payload, dict):
        if isinstance(payload.get("embedding"), list):
            raw_vec = payload["embedding"]
        elif isinstance(payload.get("embeddings"), list) and payload["embeddings"]:
            raw_vec = payload["embeddings"][0]
        elif isinstance(payload.get("data"), list) and payload["data"]:
            first = payload["data"][0]
            if isinstance(first, dict):
                raw_vec = first.get("embedding")
    if not raw_vec:
        return None
    vec = np.asarray(raw_vec, dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    return (vec / norm) if norm > 1e-12 else vec


async def aencode_semantic_text(
    text: str, *, timeout_s: float | None = None
) -> np.ndarray | None:
    """非阻塞异步编码句向量：热缓存 O(1) 命中 -> 可选外部 Embedding 服务 -> 有界线程池背压。

    队列饱和或超时时按 Fail-Open 约定记录监控计数与告警日志并返回 ''None''，
    由上层无缝降级为词法 BM25 + Ebbinghaus 排序，绝不阻塞主事件循环或前台 SSE。
    """
    truncated = (text or "").strip()[:MAX_ROUTER_TEXT_CHARS]
    if not truncated:
        return None

    eff_timeout = (
        max(0.005, float(timeout_s))
        if timeout_s is not None
        else _env_float("MOJING_EMBED_QUEUE_TIMEOUT_S", 0.25)
    )
    if timeout_s is None and not get_semantic_router().is_initialized:
        eff_timeout = max(eff_timeout, 15.0)
    sem = _get_embed_semaphore()

    remote_url = os.getenv("MOJING_SEMANTIC_EMBED_API_URL", "").strip()
    if remote_url:
        try:
            await asyncio.wait_for(sem.acquire(), timeout=eff_timeout)
        except asyncio.TimeoutError:
            observe_embed_fallback("queue_timeout")
            logger.warning("aencode_semantic_text remote queue timeout ({:.3f}s)", eff_timeout)
            return None
        try:
            return await asyncio.wait_for(
                _encode_remote_http(truncated, api_url=remote_url, timeout_s=eff_timeout),
                timeout=eff_timeout,
            )
        except asyncio.TimeoutError:
            observe_embed_fallback("exec_timeout")
            logger.warning("aencode_semantic_text remote HTTP timeout ({:.3f}s)", eff_timeout)
            return None
        except Exception as exc:
            observe_embed_fallback("http_error")
            logger.warning(
                "aencode_semantic_text remote HTTP failed ({}: {}), falling back to lexical",
                type(exc).__name__,
                exc,
            )
            return None
        finally:
            sem.release()

    # 若单测 patch 了 encode_semantic_text，或缓存未命中时走有界信号量 + 专用线程池
    sync_fn = encode_semantic_text
    if sync_fn is _CANONICAL_SYNC_ENCODE:
        cached = get_semantic_router().get_cached_embedding(truncated)
        if cached is not None:
            return cached

    t_deadline = time.perf_counter() + eff_timeout
    try:
        await asyncio.wait_for(sem.acquire(), timeout=eff_timeout)
    except asyncio.TimeoutError:
        observe_embed_fallback("queue_timeout")
        logger.warning(
            "aencode_semantic_text local ONNX queue saturated (timeout={:.3f}s), degrading to lexical",
            eff_timeout,
        )
        return None

    try:
        remaining = max(0.005, t_deadline - time.perf_counter())
        loop = asyncio.get_running_loop()
        executor = _get_embed_executor()
        return await asyncio.wait_for(
            loop.run_in_executor(executor, sync_fn, truncated),
            timeout=remaining,
        )
    except asyncio.TimeoutError:
        observe_embed_fallback("exec_timeout")
        logger.warning(
            "aencode_semantic_text executor timed out ({:.3f}s), degrading to lexical",
            eff_timeout,
        )
        return None
    except Exception as exc:
        observe_embed_fallback("error")
        logger.warning(
            "aencode_semantic_text failed ({}: {}), degrading to lexical",
            type(exc).__name__,
            exc,
        )
        return None
    finally:
        sem.release()


_CANONICAL_SYNC_ENCODE = encode_semantic_text


async def aroute_semantic(
    text: str,
    *,
    blocked_lanes: frozenset[str] = frozenset(),
    timeout_s: float | None = None,
) -> SemanticRouteResult:
    """将 Layer 1 语义路由器推理卸载至有界线程池，避免高并发 ONNX 阻塞事件循环。"""
    truncated = (text or "").strip()[:MAX_ROUTER_TEXT_CHARS]
    router = get_semantic_router()
    if (
        router.is_initialized
        and router.get_cached_embedding(truncated) is not None
    ):
        return router.predict(truncated, blocked_lanes=blocked_lanes)

    eff_timeout = (
        max(0.01, float(timeout_s))
        if timeout_s is not None
        else _env_float("MOJING_EMBED_QUEUE_TIMEOUT_S", 0.5)
    )
    sem = _get_embed_semaphore()
    try:
        await asyncio.wait_for(sem.acquire(), timeout=eff_timeout)
    except asyncio.TimeoutError:
        observe_embed_fallback("router_queue_timeout")
        logger.warning("aroute_semantic queue timeout ({:.3f}s), Fail-Open to HARD", eff_timeout)
        return SemanticRouteResult(
            lane=LANE_HARD,
            source="l1_error_fail_open",
            top1_lane=LANE_HARD,
            top1_prob=0.0,
            top2_lane=LANE_HARD,
            top2_prob=0.0,
            margin=0.0,
            probs={lane: (1.0 if lane == LANE_HARD else 0.0) for lane in VALID_LANES},
            latency_ms=round(eff_timeout * 1000.0, 3),
            error="semantic_router_queue_timeout",
        )
    try:
        loop = asyncio.get_running_loop()
        executor = _get_embed_executor()
        return await loop.run_in_executor(
            executor,
            lambda: router.predict(truncated, blocked_lanes=blocked_lanes),
        )
    finally:
        sem.release()
