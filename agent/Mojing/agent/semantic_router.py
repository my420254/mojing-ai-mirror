"""Mojing 本地 ONNX 轻量句向量语义路由器（Layer 1 向量编码 + 线性分类头 + 双阈值灰区 Fail-Open）。

使用 `fastembed` 加载量化 ONNX 多语言小句向量模型 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`
（`threads=4`，384 维，纯 CPU 单句编码耗时 ~6–10ms），在首次懒加载时对高纯度四路意图锚点库 `ANCHOR_BANK`
编码并拟合轻量 L2 正则化逻辑回归线性头，单轮推理仅执行一次 ONNX 编码与纯 NumPy `W @ x + b` Softmax 矩阵运算：
- 若命中高置信度单意图（`top1_prob >= prob_threshold` 且 `top1_prob - top2_prob >= margin_threshold`），直接走对应快路径（`chat` / `knowledge` / `action` / `hard`）；
- 若落入语义模糊、跨类双意图或低于置信度阈值的“灰区（Gray Zone）”，严格执行 Fail-Open 兜底至全工具 `hard` 主循环；
- 若模型加载或编码发生异常，记录明确错误日志并在返回值中附带 `error` 字段，同时安全 Fail-Open 至 `hard`。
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


# 四路意图名称常量（与 router.py 中的 RouteLane.value 严格一致）
LANE_CHAT = "chat"
LANE_KNOWLEDGE = "knowledge"
LANE_ACTION = "action"
LANE_HARD = "hard"
VALID_LANES: tuple[str, ...] = (LANE_CHAT, LANE_KNOWLEDGE, LANE_ACTION, LANE_HARD)

# 默认模型与 CPU 并发线程配置
DEFAULT_SEMANTIC_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DEFAULT_ONNX_THREADS = 4

# 线性分类头超参（基于 384 维 L2 单位向量做 L2 正则化多分类；C=24.0 适配单位球面句向量几何特征）
LINEAR_HEAD_C = 24.0
LINEAR_HEAD_MAX_ITER = 500
LINEAR_HEAD_SEED = 42

# 双阈值灰区 Fail-Open 默认门控阈值
DEFAULT_PROB_THRESHOLD = 0.70
DEFAULT_MARGIN_THRESHOLD = 0.22

# 单轮编码输入文本最大截断长度（防止恶意万字长文本阻塞 ONNX 分词与推理）
MAX_ROUTER_TEXT_CHARS = 512


@dataclass(frozen=True, slots=True)
class SemanticRouteResult:
    """Layer 1 语义路由单次判定结果与可观测遥测载荷。"""

    lane: str
    source: str  # l1_semantic | l1_gray_fail_open | l1_error_fail_open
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


# 高纯度四路意图锚点库（严格禁止与 Golden / Adversarial 测试集出现归一化重名样本）
ANCHOR_BANK: dict[str, tuple[str, ...]] = {
    LANE_ACTION: (
        # 中文开/关灯与照明控制
        "把屋里的灯点亮",
        "给我开一下照明",
        "麻烦关闭镜前灯",
        "熄灭补光灯",
        "开启镜子光源",
        "把灯灭了",
        # 英文与中英混写控灯/亮度/音量控制
        "light on",
        "light off",
        "open lighting",
        "close the lamp",
        "power off the mirror lamp",
        "brighter light",
        "darker light",
        "louder volume",
        "lower sound",
        "turn on lighting",
        "switch on cosmetic light",
        "open 照明",
        "close 灯光",
        "turn 亮一点",
        "sound 开大些",
        "mute 语音播报",
        "switch to 阅读光",
        "change to 通勤光",
        # 中文口语亮度/隐式抱怨照明与色温/场景光（涵盖场景模式名称）
        "照明再柔和增亮一些",
        "光线刺眼调低亮度",
        "屏幕太亮晃眼睛降暗",
        "屋里昏暗看不太真切亮些",
        "调高补光灯亮度档位",
        "光照太冷调回暖色调",
        "色温切换至温暖黄光",
        "把色温调整为暖色光",
        "色温调偏冷白一点",
        "开启护肤光",
        "请把灯光切换为护肤光模式",
        "切换至日常通勤光",
        "换成直播光模式",
        "改用阅读光照明",
        "换到卸妆光模式",
        # 音量与离开房间动作
        "说话声音太响了调轻些",
        "语音播报再响亮一点",
        "先把喇叭静音不要发声",
        "关闭音频声音输出",
        "我要出门去忙了待机吧",
        "我现在出门去公司啦",
        "洗手间没人了离开房间",
        "我先走一步离开这儿",
    ),
    LANE_CHAT: (
        # 中英文日常问候（含“魔镜”对称称呼，防止含“魔镜”词的寒暄被吸向 ACTION/HARD）
        "哈喽晚上好",
        "下午好呀",
        "早安新的一天",
        "晚上好呀小魔镜",
        "魔镜你在做什么呢",
        "hello nice to meet you",
        "good morning friend",
        "good evening",
        "hey how are you",
        # 致谢与纯确认
        "非常感谢你的贴心帮忙",
        "太感谢了辛苦你",
        "谢谢你的温暖陪伴",
        "多谢解答好贴心",
        "thanks a lot",
        "thank you so much",
        "okay got it",
        # 情绪共情、闲聊陪伴与告别
        "你说话真温柔好喜欢你",
        "哈哈哈哈你也太逗了",
        "今天下班心情超开心",
        "哇好厉害呀你真聪明",
        "无聊陪我随便唠两句吧",
        "最近工作好累想放空休息",
        "先不打扰你啦晚安好梦",
        "我先去休息了明天见",
        "拜拜祝你开心每一天",
        "goodbye see you tomorrow",
        "bye bye",
        "好哒我知道咯",
        "没啥大事就想叫你一声",
        "收到没问题呀",
        "真棒点赞",
        "周末宅在家里看剧真惬意",
        "忙完啦终于可以歇口气",
        "陪我聊聊天解解闷吧",
        "你平时空闲都在干什么呀",
        "哈哈不打扰了先聊到这里",
    ),
    LANE_KNOWLEDGE: (
        # 通用成分机制与搭配科普
        "烟酰胺搭配抗坏血酸提亮的化学机理是什么",
        "视黄醇和胜肽平时可以一起用吗",
        "果酸和水杨酸主要作用机制有何差异",
        "神经酰胺在修护皮肤屏障时发挥什么作用",
        "透明质酸大分子和小分子补水原理不同在哪里",
        "传明酸和熊果苷哪个美白通路更温和",
        "多肽和玻色因抗初老的原理怎么理解",
        "蓝铜胜肽为什么不能和强酸类精华同时叠涂",
        "美白精华里常见活性成分比如熊果苷和377平时安全吗",
        "日常早C晚A美白抗老搭配应该怎么安排顺序",
        # 通用护肤步骤、肤质与清洁科普
        "中性皮肤早晚基础护理步骤怎么安排",
        "化妆水乳液精华面霜日常涂抹先后顺序怎么排",
        "早晨日常出门之前需要涂抹防晒乳吗",
        "油敏皮挑选清洁产品要注意避开哪些表活",
        "干性肌肤换季起皮平时应该怎么科学补水",
        "混油皮夏天T区出油多怎么维持水油平衡",
        "洁面后先拍爽肤水还是直接涂乳液效果更好",
        "防晒系数SPF和PA各自代表哪类紫外线防护",
        "物理防晒和化学防晒只用洗面奶能洗净吗还用不用卸",
        "泥膜清洁频次太高会破坏皮肤角质层吗",
        "涂完保湿精华之后要不要再加锁水面霜",
        "片状补水面膜敷完到底需不需要清水洗掉",
        "涂泥膜浮出粉刺白头之后下一步应该怎么清理",
        "初次使用A醇怎样建立耐受不易泛红脱皮",
        "刷高浓度水杨酸出现刺痛脱屑应该怎么处理",
        "抗老眼霜早上涂还是晚上涂一次就够了",
        # 通用症状常识、特殊人群与“暗/光/声”同形词科普（严禁触发 ACTION 或 HARD）
        "熬夜之后脸色蜡黄暗沉发暗是什么原因",
        "为什么脸部肤色经常显得暗沉没有光泽该怎么护理",
        "想让素颜透亮改善面部暗黄平时怎么护理",
        "两颊皮肤平时容易反复发红发热怎么日常维稳",
        "脸部经常红血丝发烫平时护理需要注意哪些细节",
        "请问一下我脸最近老是泛红发痒是怎么回事",
        "哈喽想请教一下平时鼻翼出油和黑头怎么清理干净",
        "新买回来的美白产品含烟酰胺或熊果苷成分安全温和吗",
        "下巴反复冒红肿闭口和哪些日常习惯有关",
        "孕妇孕期挑选防晒霜和护肤品必须避开哪些成分",
        "护肤品为什么要避光阴凉密封保存才不会失活",
        "上底妆选水光肌妆效还是雾面哑光妆效更好",
        "手机屏幕蓝光长期照射会导致面部光老化吗",
        "天气干燥嗓子嘶哑喉咙干痛说话声音沙哑喝什么水舒缓",
        "痘贴吸饱之后跟低浓度酸类精华一起贴会不会太刺激",
        # 硬件说明书参数与光谱知识问答（与 L0 屏蔽 action 协同，明确归属 KNOWLEDGE）
        "LED美容镜补光灯的最大显色指数和流明数值是怎么规定的",
        "产品说明书上面注明的输入电压和额定功率瓦数参数是什么含义",
        "智能镜子最高支持多少尼特亮度和哪些照明档位参数",
        "化妆镜几种不同照明模式对应的色温K值范围一般怎么划分",
        "高显色自然补光灯光谱波长长期照射会让人晒黑吗",
        "硬件规格书里的无极调光与分档调光技术差异在哪里",
        "台灯与化妆镜在色温参数调节原理上有什么不同",
        "这款化妆镜出厂设计的灯光预设种类共有多少种",
    ),
    LANE_HARD: (
        # 私人护肤柜读写与个人库存检索
        "帮我翻一下我的护肤柜里还剩几瓶保湿水",
        "把刚才识别的这支修护乳液存进我的柜子",
        "从我的护肤柜里移除那瓶已经用空了的精华",
        "检查下我私人柜子里哪几样护肤品快过期了",
        "帮我查一下已存入护肤柜里那支乳液的备案成分",
        "按我护肤柜现在有的东西帮我排个早晚流程",
        "核对一下我私人护肤柜记录中的洁面产品适不适合混油皮",
        # 品牌专论检索与深度研究
        "帮我深度检索一下修丽可CE精华的配方详情和口碑",
        "去查一查兰蔻菁纯面霜具体备案成分和致痘风险",
        "做一份完整的视黄醇抗衰机制与临床对比深度研究报告",
        "给我把皮肤屏障修护和肽类抗衰的深研报告跑起来",
        # 拍照测肤、肌肤日记与历史对比
        "拍张照帮我做个全脸肤质与毛孔诊断",
        "根据今天状态生成我今天的个人肌肤日记",
        "调出我上个月拍的测肤记录对比一下变化曲线",
        "对比我近两个月护肤前后评分的历史变化记录",
        "帮我评估一下额头刚拍到的这几颗痘痘",
        "开始今天的全面测肤流程并出分析报告",
        # 实时天气/紫外线与行程护肤
        "查询一下成都今天的气温湿度和紫外线强不强",
        "外面今天阳光毒不毒下不下雨要不要带伞",
        "明天要去杭州出差那边的气候天气适合涂什么",
        "看看现在我所在城市适不适合户外长时间防晒",
        # 定时提醒与闹钟
        "晚上十点准时提醒我涂抹抗老精华",
        "定个明天早上七点半的护肤打卡闹钟",
        "过二十分钟记得叫我把清洁泥膜洗掉",
        # 个人长期记忆、方案延续与实体代词指代
        "我之前跟你说过我绝对不能用的过敏成分是什么",
        "按我一直以来的护肤计划继续今晚的方案",
        "结合我个人的油敏肤质帮我调整当前护理方案",
        "刚才聊到的那款净透洁面帮我确认一下适不适合我",
        "查一查我之前上传过的过敏原体检文档里怎么写",
        "上次医生提醒我的禁忌护肤事项你记不记得",
        # 实时设备状态遥测与异步进度查询
        "查询一下系统目前的电池电量和WiFi网络连接状态",
        "机器现在处于在线状态吗还剩多少百分比电量",
        "刚才提交的深度报告任务跑到哪一步了",
        # 典型多意图复合句（动作/对话+工具复合诉求）
        "把灯光亮度调柔和一点再顺便帮我测个肤",
        "先开一下暖光照明然后再查查我柜子里还有什么东西",
        "关掉镜前灯然后跟我讲讲烟酰胺搭配注意什么",
        "声音开轻点顺便看看今天上海气温几度",
        "切换成冷白光顺带提醒我明早按时涂眼霜",
        "开灯并且帮我检索下赫莲娜黑绷带核心成分",
        "帮我查查我的肌肤日记生成进度另外开一下夜灯",
        "把这支刚拆封的精华帮我录入柜子顺便把灯关掉",
        "顺便帮我看下外面今天紫外线指数高吗要不要补防晒",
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
        """线程安全的懒加载（仅执行一次 ONNX 初始化与锚点线性头拟合）。"""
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
                    f"ANCHOR_BANK 必须完整覆盖四路意图 {VALID_LANES}，当前仅包含 {sorted(set(labels))}"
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
        embed_fn = self._embedder.embed
        is_mock = getattr(type(embed_fn), "__module__", "").startswith("unittest.mock")
        if not is_mock:
            with self._vec_cache_lock:
                cached = self._vec_cache.get(text)
                if cached is not None:
                    self._vec_cache.move_to_end(text)
                    return cached

        raw = next(embed_fn([text]))
        vec = np.asarray(raw, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-12:
            vec = vec / norm

        if not is_mock:
            with self._vec_cache_lock:
                self._vec_cache[text] = vec
                self._vec_cache.move_to_end(text)
                while len(self._vec_cache) > self._vec_cache_maxsize:
                    self._vec_cache.popitem(last=False)
        return vec

    def get_cached_embedding(self, text: str) -> np.ndarray | None:
        """快速读取热路径 LRU 句向量缓存（命中时零线程切换开销）。"""
        truncated = (text or "").strip()[:MAX_ROUTER_TEXT_CHARS]
        if not truncated:
            return None
        with self._vec_cache_lock:
            cached = self._vec_cache.get(truncated)
            if cached is not None:
                self._vec_cache.move_to_end(truncated)
            return cached

    def encode_text(self, text: str) -> np.ndarray | None:
        """暴露只读 384 维归一化句向量编码（优先命中路由阶段已算好的 LRU 缓存）。"""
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

            return SemanticRouteResult(
                lane=LANE_HARD,
                source="l1_gray_fail_open",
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
    """获取进程级全局共享的 `LocalSemanticRouter` 单例。"""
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
    """显式预热全局语义路由器（可在 FastAPI lifespan 或压测脚本前调用）。"""
    router = get_semantic_router()
    return router.ensure_initialized()


def reset_semantic_router_for_tests() -> None:
    """重置全局语义路由器单例，供单元与故障注入测试隔离状态使用。"""
    global _GLOBAL_SEMANTIC_ROUTER
    with _GLOBAL_ROUTER_LOCK:
        _GLOBAL_SEMANTIC_ROUTER = None


def encode_semantic_text(text: str) -> np.ndarray | None:
    """获取进程共享 ONNX MiniLM 的归一化 384 维句向量（同轮命中路由 LRU 时零推理开销）。"""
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
    """重置异步编码线程池、信号量与 HTTP 客户端状态（仅供单元测试隔离使用）。"""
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

    队列饱和或超时时按 Fail-Open 约定记录监控计数与告警日志并返回 ``None``，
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
