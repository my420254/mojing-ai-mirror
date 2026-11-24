"""外部面部皮肤报告的固定 Markdown 模板渲染与自动入库模块(写入 ''PersonalRagStore'')。

实现个人面部健康知识库“双通道入库架构”中的通道 A：
- 通道 A：自动将来自 SkinProcessor(多维测肤分析)、DeepResearch(深度护肤报告)与
  SkinDiary(每日肌肤日记与生活建议)的已完成外部报告格式化为结构化模板，并索引至
  ''agent.personal_rag_chunks''；完整保留 ''detected_at''、''task_id''/''report_id''、
  五维雷达分、分区肤况发现、''image_url'' 与 ''face_crop_urls''，确保跨天照片与肤况对比开箱即用。
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
from typing import Any

from loguru import logger

from Mojing.rag.doc_ingestion import ParsedDocument, chunk_document_parent_child
from Mojing.rag.personal_rag_store import PersonalRagStore


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value or "").strip()
    if not text:
        return datetime.now(UTC)
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except Exception:
        return datetime.now(UTC)


def format_skin_analysis_markdown(
    *,
    task_id: str,
    user_id: str,
    detected_at: str,
    image_url: str = "",
    service_content: dict[str, Any] | None = None,
    summary_payload: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """将 SkinProcessor 四层测肤分析结果渲染为固定结构化的 Markdown 档案模板。"""
    sc = service_content if isinstance(service_content, dict) else {}
    sp = summary_payload if isinstance(summary_payload, dict) else {}
    data_obj = sc.get("data") if isinstance(sc.get("data"), dict) else {}
    content_json = data_obj.get("content_json") if isinstance(data_obj.get("content_json"), dict) else {}
    result_obj = content_json.get("result") if isinstance(content_json.get("result"), dict) else sc

    l1 = result_obj.get("layer1_skin_nature") if isinstance(result_obj.get("layer1_skin_nature"), dict) else {}
    l2 = result_obj.get("layer2_region_problems") if isinstance(result_obj.get("layer2_region_problems"), dict) else {}
    l3 = result_obj.get("layer3_comprehensive") if isinstance(result_obj.get("layer3_comprehensive"), dict) else {}
    l4 = result_obj.get("layer4_dimensions") if isinstance(result_obj.get("layer4_dimensions"), dict) else {}

    dt_str = str(detected_at or sc.get("timestamps", {}).get("created_at") or datetime.now(UTC).isoformat())
    date_short = dt_str[:10]
    stage = str(l1.get("skin_age_stage") or sp.get("stage") or "年轻肌").strip()
    tone = str(l1.get("skin_tone") or sp.get("tone_type") or "暖调二白").strip()
    oil_type = str((l1.get("skin_type") or {}).get("oil_type") or sp.get("skin_type") or "混合性皮肤").strip()
    oil_desc = str((l1.get("skin_type") or {}).get("oil_desc") or sp.get("oil_desc") or "").strip()

    overall_summary = str(
        l3.get("overall_summary")
        or (sc.get("content") or {}).get("summary")
        or sp.get("summary")
        or "面部皮肤多维度光学分析完成"
    ).strip()
    advantages = l3.get("skin_advantages") if isinstance(l3.get("skin_advantages"), list) else []
    care_focus = l3.get("care_focus") if isinstance(l3.get("care_focus"), list) else []

    object_refs = data_obj.get("object_refs") if isinstance(data_obj.get("object_refs"), list) else []
    face_crop_urls: list[str] = []
    for ref in object_refs:
        if isinstance(ref, dict):
            url = str(ref.get("url") or ref.get("presigned_url") or ref.get("object_key") or "").strip()
            if url:
                face_crop_urls.append(url)
                if not image_url and str(ref.get("role") or "") in ("source_image", "original", "face"):
                    image_url = url

    lines: list[str] = [
        f"# 面部皮肤检测归档报告（{date_short}）",
        "",
        "## 一、检测档案元数据",
        f"- **检测日期**：{date_short}",
        f"- **检测时间戳 (detected_at)**：{dt_str}",
        f"- **检测任务编号 (task_id)**：`{task_id}`",
        f"- **用户编号 (user_id)**：`{user_id}`",
        f"- **面部原图链接 (image_url)**：{image_url or '已归档至对象存储'}",
    ]
    if face_crop_urls:
        lines.append(f"- **面部局部特写切片 (face_crop_urls)**：{', '.join(face_crop_urls[:6])}")
    lines.extend(
        [
            "",
            "## 二、基础肤质与综合总评",
            f"- **肤龄阶段**：{stage}",
            f"- **肤色调**：{tone}",
            f"- **肤质类型**：{oil_type}" + (f"（{oil_desc}）" if oil_desc else ""),
            f"- **面部综合总评**：{overall_summary}",
        ]
    )
    if advantages:
        lines.append(f"- **面部皮肤优势**：{'、'.join(str(x) for x in advantages)}")
    if care_focus:
        lines.append(f"- **近期核心护理关注点**：{'、'.join(str(x) for x in care_focus)}")

    lines.extend(
        [
            "",
            "## 三、五维面部状态评分表",
            "",
            "| 评估维度 | 评分/状态 | 视觉诊断依据 |",
            "| :--- | :--- | :--- |",
        ]
    )
    dim_map = [
        ("匀净度", "evenness"),
        ("水油平衡", "oil_water_balance"),
        ("纹理细腻度", "texture_fineness"),
        ("紧致抗老度", "firmness_anti_aging"),
        ("屏障健康度", "skin_health"),
    ]
    radar_scores: dict[str, Any] = {}
    for label, key in dim_map:
        d_item = l4.get(key) if isinstance(l4.get(key), dict) else {}
        score_val = d_item.get("score") if d_item.get("score") is not None else d_item.get("status") or "良好"
        reason_val = str(d_item.get("reason") or d_item.get("description") or "状态平稳").replace("\n", " ").strip()
        radar_scores[label] = score_val
        lines.append(f"| {label} | {score_val} | {reason_val} |")

    if not l4 and isinstance(sp.get("radar_dimensions"), list):
        for item in sp["radar_dimensions"]:
            if isinstance(item, dict):
                nm = str(item.get("name") or item.get("label") or "维度")
                sc_val = item.get("score") or item.get("value") or 80
                desc_val = str(item.get("desc") or item.get("reason") or "正常")
                radar_scores[nm] = sc_val
                lines.append(f"| {nm} | {sc_val} | {desc_val} |")

    lines.extend(
        [
            "",
            "## 四、分部位面部皮肤发现明细表",
            "",
            "| 面部区域 | 问题类别 | 细分表现 | 严重程度 | 局部视觉表现与定位依据 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    region_map = [
        ("额头", "forehead"),
        ("鼻子及鼻翼", "nose"),
        ("左脸颊", "left_cheek"),
        ("右脸颊", "right_cheek"),
        ("眼周区域", "eye_area"),
        ("下巴及口周", "chin"),
    ]
    finding_count = 0
    for r_label, r_key in region_map:
        r_obj = l2.get(r_key) if isinstance(l2.get(r_key), dict) else {}
        problems = r_obj.get("problems") if isinstance(r_obj.get("problems"), list) else []
        for prob in problems:
            if not isinstance(prob, dict):
                continue
            cat = str(prob.get("category") or prob.get("name") or "面部发现").strip()
            sub = str(prob.get("subtype") or cat).strip()
            sev = str(prob.get("severity") or "轻度").strip()
            rea = str(prob.get("reasoning") or prob.get("description") or "").replace("\n", " ").strip()
            lines.append(f"| {r_label} | {cat} | {sub} | {sev} | {rea} |")
            finding_count += 1

    if finding_count == 0 and isinstance(sp.get("issues"), list):
        for iss in sp["issues"]:
            if isinstance(iss, dict):
                reg = str(iss.get("region") or iss.get("area") or "面部局部")
                cat = str(iss.get("type") or iss.get("name") or "皮肤发现")
                sev = str(iss.get("severity") or iss.get("level") or "轻度")
                rea = str(iss.get("description") or iss.get("summary") or "")
                lines.append(f"| {reg} | {cat} | {cat} | {sev} | {rea} |")
                finding_count += 1

    if finding_count == 0:
        lines.append("| 全脸各区 | 表观稳定 | 无急性异常病灶 | 正常 | 面部整体屏障状态稳定 |")

    metadata = {
        "report_kind": "skin_analysis",
        "task_id": task_id,
        "user_id": user_id,
        "detected_at": dt_str,
        "detected_date": date_short,
        "skin_type": oil_type,
        "image_url": image_url,
        "face_crop_urls": face_crop_urls[:6],
        "radar_scores": radar_scores,
    }
    return "\n".join(lines).strip() + "\n", metadata


def format_deep_report_markdown(
    *,
    report_id: str,
    user_id: str,
    created_at: str,
    report_payload: dict[str, Any],
    image_analysis_task_id: str = "",
) -> tuple[str, dict[str, Any]]:
    """将 DeepResearch 深度护肤报告结构化渲染为固定 Markdown 档案模板。"""
    rp = report_payload if isinstance(report_payload, dict) else {}
    dt_str = str(created_at or rp.get("created_at") or datetime.now(UTC).isoformat())
    date_short = dt_str[:10]
    overall_score = rp.get("overall_score") or 82
    signals = rp.get("signal_names") if isinstance(rp.get("signal_names"), list) else []
    skin_image_url = str(rp.get("skin_image_url") or "").strip()
    summary = str(rp.get("summary") or "面部深度护肤研究报告").strip()
    raw_md = str(rp.get("report_markdown") or rp.get("content_markdown") or "").strip()

    overview = rp.get("overview_json") if isinstance(rp.get("overview_json"), dict) else {}
    decode = rp.get("decode_json") if isinstance(rp.get("decode_json"), dict) else {}
    secret = rp.get("secret_json") if isinstance(rp.get("secret_json"), dict) else {}
    track = rp.get("track_json") if isinstance(rp.get("track_json"), dict) else {}

    lines: list[str] = [
        f"# 面部深度护肤研究归档报告（{date_short}）",
        "",
        "## 一、深度报告元数据与照片锚点",
        f"- **报告日期**：{date_short}",
        f"- **生成时间戳 (created_at)**：{dt_str}",
        f"- **深度报告编号 (report_id)**：`{report_id}`",
        f"- **关联面部检测任务 (image_analysis_task_id)**：`{image_analysis_task_id or rp.get('image_analysis_task_id') or ''}`",
        f"- **面部综合评分 (overall_score)**：{overall_score} 分",
        f"- **核心面部信号标签 (signal_names)**：{'、'.join(str(s) for s in signals) if signals else '水油均衡、屏障养护'}",
        f"- **关联面部检测照片 (skin_image_url)**：{skin_image_url or '已关联当次面部检测原图'}",
        "",
        "## 二、核心诊断总览与问题解码",
        f"- **报告核心结论**：{summary}",
    ]

    if overview:
        ov_title = str(overview.get("headline") or overview.get("title") or "").strip()
        if ov_title:
            lines.append(f"- **阶段定调**：{ov_title}")
    if decode:
        causes = decode.get("rootCauses") or decode.get("causes") or decode.get("signals") or []
        if isinstance(causes, list) and causes:
            lines.append("")
            lines.append("### 面部问题成因拆解表")
            lines.append("| 关注信号/部位 | 生理与环境成因分析 | 护理干预优先级 |")
            lines.append("| :--- | :--- | :--- |")
            for item in causes[:8]:
                if isinstance(item, dict):
                    nm = str(item.get("name") or item.get("title") or item.get("label") or "面部信号").strip()
                    desc = str(item.get("mechanism") or item.get("description") or item.get("summary") or item.get("analysis") or "").replace("\n", " ").strip()
                    prio = str(item.get("severity") or item.get("priority") or "重点关注").strip()
                    lines.append(f"| {nm} | {desc[:160]} | {prio} |")

    if secret:
        lines.append("")
        lines.append("## 三、分时护肤方案与成分避雷建议")
        for key, label in (("morning", "晨间防护流程"), ("evening", "晚间修护流程"), ("avoid", "禁忌与避雷成分")):
            val = secret.get(key)
            if isinstance(val, (dict, list)) and val:
                lines.append(f"- **{label}**：`{json.dumps(val, ensure_ascii=False)[:400]}`")

    if track:
        lines.append("")
        lines.append("## 四、周期复测与内调生活方式建议")
        lines.append(f"- **追踪建议摘要**：`{json.dumps(track, ensure_ascii=False)[:500]}`")

    if raw_md:
        lines.extend(
            [
                "",
                "## 五、深度研究完整分析正文",
                "",
                raw_md,
            ]
        )

    metadata = {
        "report_kind": "deep_report",
        "report_id": report_id,
        "user_id": user_id,
        "created_at": dt_str,
        "detected_date": date_short,
        "image_analysis_task_id": image_analysis_task_id or str(rp.get("image_analysis_task_id") or ""),
        "overall_score": overall_score,
        "signal_names": signals,
        "skin_image_url": skin_image_url,
    }
    return "\n".join(lines).strip() + "\n", metadata


def format_skin_diary_markdown(
    *,
    diary_id: str,
    user_id: str,
    diary_date: str,
    diary_payload: dict[str, Any],
    source_task_id: str = "",
) -> tuple[str, dict[str, Any]]:
    """将每日肌肤日记与作息饮食建议渲染为固定 Markdown 档案模板。"""
    dp = diary_payload if isinstance(diary_payload, dict) else {}
    date_short = str(diary_date or dp.get("diary_date") or dp.get("date") or datetime.now(UTC).isoformat()[:10])[:10]
    state = str(dp.get("stateLabel") or dp.get("state") or "状态稳定").strip()
    summary = str(dp.get("summary") or "今日完成面部护肤记录").strip()
    skin_image_url = str(dp.get("skin_image_url") or (dp.get("sourceImageUrls") or [""])[0] if isinstance(dp.get("sourceImageUrls"), list) and dp.get("sourceImageUrls") else dp.get("skin_image_url") or "").strip()

    chips = dp.get("chips") if isinstance(dp.get("chips"), list) else []
    chip_labels = [
        str(c.get("label") or c.get("name") or "")
        for c in chips
        if isinstance(c, dict) and (c.get("label") or c.get("name"))
    ]

    morning_steps = dp.get("morning_steps") or dp.get("morningSteps") or dp.get("morning_routine") or []
    evening_steps = dp.get("evening_steps") or dp.get("eveningSteps") or dp.get("evening_routine") or []
    tips = dp.get("skincare_tips") or dp.get("advice_json") or []

    lines: list[str] = [
        f"# 每日肌肤日记归档（{date_short}）",
        "",
        "## 一、肌肤日记元数据",
        f"- **日记日期 (diary_date)**：{date_short}",
        f"- **日记编号 (diary_id)**：`{diary_id}`",
        f"- **关联面部检测任务 (source_task_id)**：`{source_task_id or dp.get('source_task_id') or dp.get('task_id') or ''}`",
        f"- **当日肤况定调**：{state}",
        f"- **当日肤况标签**：{'、'.join(chip_labels) if chip_labels else '日常稳态维护'}",
        f"- **当日面部照片 (skin_image_url)**：{skin_image_url or '无当日新增拍照（延续最近一次面部检测建档）'}",
        f"- **当日状态小结**：{summary}",
        "",
        "## 二、晨间与晚间护肤打卡方案表",
        "",
        "| 时段 | 步骤序号 | 使用产品/护理动作 | 用量与手法说明 | 针对部位与功效原因 |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for slot_label, steps in (("晨间护肤", morning_steps), ("晚间护肤", evening_steps)):
        if isinstance(steps, list):
            for idx, st in enumerate(steps, start=1):
                if isinstance(st, dict):
                    title = str(st.get("title") or st.get("product") or st.get("step") or f"第{idx}步").strip()
                    usage = str(st.get("usage") or st.get("desc") or st.get("usage_summary") or "").replace("\n", " ").strip()
                    reason = str(st.get("selection_reason") or st.get("effect") or st.get("focus_area") or "日常养护").replace("\n", " ").strip()
                    lines.append(f"| {slot_label} | Step {idx} | {title} | {usage} | {reason} |")

    if isinstance(tips, list) and tips:
        lines.extend(
            [
                "",
                "## 三、当日生活作息与环境护理建议",
            ]
        )
        for t in tips:
            if isinstance(t, dict):
                t_title = str(t.get("title") or t.get("category") or "生活建议").strip()
                t_body = str(t.get("body") or t.get("desc") or t.get("content") or "").strip()
                lines.append(f"- **{t_title}**：{t_body}")
            elif isinstance(t, str) and t.strip():
                lines.append(f"- {t.strip()}")

    metadata = {
        "report_kind": "skin_diary",
        "diary_id": diary_id,
        "user_id": user_id,
        "diary_date": date_short,
        "source_task_id": source_task_id or str(dp.get("source_task_id") or ""),
        "state": state,
        "chip_labels": chip_labels,
        "skin_image_url": skin_image_url,
    }
    return "\n".join(lines).strip() + "\n", metadata


async def ingest_external_report_to_personal_rag(
    personal_rag_store: PersonalRagStore | None,
    *,
    tenant_key: str,
    report_kind: str,
    report_id: str,
    doc_name: str,
    markdown: str,
    metadata: dict[str, Any] | None = None,
    recorded_at: datetime | str | None = None,
) -> int:
    """对外部服务生成的面部报告执行父子切块、向量编码并幂等写入 ''agent.personal_rag_chunks''。"""
    if personal_rag_store is None:
        return 0
    tkey = str(tenant_key or "").strip()
    rid = str(report_id or "").strip()
    if not tkey or not rid or not str(markdown or "").strip():
        return 0

    doc_id = f"ext_{report_kind}_{rid}"
    source_type = f"external_{report_kind}"
    parsed = ParsedDocument(
        doc_id=doc_id,
        doc_name=doc_name,
        markdown=markdown,
        metadata={
            "source_channel": "external_service_auto_ingest",
            "source_path": f"external://{report_kind}/{rid}",
            "report_kind": report_kind,
            "report_id": rid,
            **(metadata or {}),
        },
    )
    chunks = chunk_document_parent_child(parsed)
    if not chunks:
        return 0
    dt = _parse_dt(recorded_at or (metadata or {}).get("detected_at") or (metadata or {}).get("created_at") or (metadata or {}).get("diary_date"))
    await personal_rag_store.delete_document(tenant_key=tkey, doc_id=doc_id)
    count = await personal_rag_store.upsert_document_chunks(
        tenant_key=tkey,
        chunks=chunks,
        source_type=source_type,
        recorded_at=dt,
    )
    logger.info(
        "Auto-ingested external report into PersonalRagStore: tenant={} kind={} doc_id={} chunks={} date={}",
        tkey,
        report_kind,
        doc_id,
        count,
        dt.isoformat(),
    )
    return count
