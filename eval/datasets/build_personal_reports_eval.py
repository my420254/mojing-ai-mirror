"""Build a realistic 20-document single-user de-identified personal report eval pack.

Complies with PRD_AND_BOUNDARIES.md Section 4.9 ("评测只能使用脱敏的假报告").
Creates 6 Easy + 7 Medium + 5 Hard synthetic Chinese reports (plus 2 retained real
public medical/picture fixtures in `hard/` = 20 total documents) covering:
- .md / .docx / multi-page .pdf (with lab tables & reference ranges)
- .jpg / .png phone photos (clear, blurry, partial overexposed)
"""
from __future__ import annotations

from pathlib import Path

from docx import Document as DocxDocument
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

BASE = Path(__file__).resolve().parent / "personal_reports_eval"
FONT_PATH = "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"


def _setup_pdf_font() -> str:
    font_name = "WQY"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, FONT_PATH, subfontIndex=0))
    return font_name


def _write_pdf(path: Path, title: str, subtitle: str, sections: list[tuple[str, list[str], list[list[str]] | None]]) -> None:
    font_name = _setup_pdf_font()
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("ZH1", parent=styles["Heading1"], fontName=font_name, fontSize=15, leading=20)
    h2 = ParagraphStyle("ZH2", parent=styles["Heading2"], fontName=font_name, fontSize=12, leading=16)
    body = ParagraphStyle("ZBody", parent=styles["Normal"], fontName=font_name, fontSize=10, leading=15)
    tcell = ParagraphStyle("ZCell", parent=styles["Normal"], fontName=font_name, fontSize=9, leading=13)

    story = [Paragraph(title, h1), Paragraph(subtitle, body), Spacer(1, 10)]
    for idx, (sec_title, paras, table_rows) in enumerate(sections):
        if idx > 0 and sec_title.startswith("[PAGEBREAK]"):
            story.append(PageBreak())
            sec_title = sec_title.replace("[PAGEBREAK]", "").strip()
        story.append(Paragraph(sec_title, h2))
        for p in paras:
            story.append(Paragraph(p, body))
        if table_rows:
            wrapped = [[Paragraph(str(c), tcell) for c in row] for row in table_rows]
            tbl = Table(wrapped, repeatRows=1)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(Spacer(1, 6))
            story.append(tbl)
        story.append(Spacer(1, 10))

    doc = SimpleDocTemplate(str(path), pagesize=A4)
    doc.build(story)


def _write_docx(path: Path, title: str, paras: list[str], tables: list[list[list[str]]] | None = None) -> None:
    doc = DocxDocument()
    doc.add_heading(title, level=1)
    for p in paras:
        doc.add_paragraph(p)
    for rows in tables or []:
        tbl = doc.add_table(rows=len(rows), cols=len(rows[0]))
        tbl.style = "Table Grid"
        for r_i, row in enumerate(rows):
            for c_i, val in enumerate(row):
                tbl.cell(r_i, c_i).text = val
    doc.save(str(path))


def _write_report_image(
    path: Path,
    header: str,
    lines: list[str],
    *,
    blur_radius: float = 0.0,
    dark: bool = False,
    overexpose_bottom: bool = False,
) -> None:
    bg = (28, 30, 34) if dark else (248, 249, 251)
    fg = (90, 92, 96) if dark else (25, 28, 32)
    img = Image.new("RGB", (1100, 820), color=bg)
    draw = ImageDraw.Draw(img)
    font_h = ImageFont.truetype(FONT_PATH, 28)
    font_b = ImageFont.truetype(FONT_PATH, 20)
    draw.text((48, 36), header, fill=fg, font=font_h)
    draw.line([(48, 82), (1050, 82)], fill=(140, 145, 155), width=2)
    y = 108
    for ln in lines:
        draw.text((48, y), ln, fill=fg, font=font_b)
        y += 42
    if overexpose_bottom:
        draw.rectangle([(450, 480), (1060, 760)], fill=(252, 252, 252))
    if blur_radius > 0:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur_radius))
    img.save(str(path), quality=92)


def main() -> None:
    easy = BASE / "easy"
    med = BASE / "medium"
    hard = BASE / "hard"
    for d in (easy, med, hard):
        d.mkdir(parents=True, exist_ok=True)

    # ==================== EASY (6 docs) ====================
    (easy / "easy_01_allergy_note.md").write_text(
        "# 个人已知过敏史备忘（2026-09-18）\n\n"
        "- 变性乙醇（酒精）：涂抹高酒精化妆水 5 分钟内双颊发烫泛红。\n"
        "- 奥克立林（Octocrylene）：眼周涂抹含该成分的化学防晒出现明显熏眼流泪。\n"
        "- 甲基异噻唑啉酮（MIT）：曾于 2025 年使用含 MIT 洁面后耳后接触性皮炎。\n",
        encoding="utf-8",
    )
    (easy / "easy_02_pregnancy_plan.md").write_text(
        "# 备孕阶段护肤停用清单记录（2026-10-03）\n\n"
        "- 计划于 2026 年 11 月起备孕。\n"
        "- 已封存停用：含视黄醇（A醇）精华、2% 水杨酸调理棉片。\n"
        "- 保留基础护理：神经酰胺修护乳、泛醇 B5 面霜、纯物理防晒霜。\n",
        encoding="utf-8",
    )
    (easy / "easy_03_m22_postop_notes.md").write_text(
        "# 光子嫩肤（M22）第 1 次术后医嘱单（2026-10-15）\n\n"
        "- 治疗日期：2026-10-15，能量模式：560nm/590nm 温和嫩肤退红。\n"
        "- 术后 0~72 小时：冷开水洗脸，每日 1 片医用透明质酸敷料，暂停一切酸类与美白精华。\n"
        "- 术后第 7 天后：若无泛红刺痛可逐步恢复温和防晒与保湿。\n",
        encoding="utf-8",
    )
    _write_docx(
        easy / "easy_04_derm_visit_summary.docx",
        "脱敏皮肤科门诊初诊简记（2026-08-20）",
        [
            "就诊人：测试用户A（女，29岁，脱敏样本）",
            "主诉：两颊阵发性潮红 3 个月，遇热加重，偶有轻微刺痛。",
            "门诊记录建议：精简护肤，避免热水烫洗与去角质，防晒以硬防晒及温和物理防晒为主，2 周后复诊。",
        ],
    )
    (easy / "easy_05_skincare_reaction_log.md").write_text(
        "# 换季刺痛反应日记（2026-10-28）\n\n"
        "- 换季降温后涂抹平时使用的果酸精华出现两颊刺痛脱皮。\n"
        "- 停用果酸并连续使用 3:1:1 神经酰胺修护霜 5 天后刺痛缓解。\n",
        encoding="utf-8",
    )
    (easy / "easy_06_dental_unrelated.md").write_text(
        "# 口腔科常规洁牙记录（2026-07-11）\n\n"
        "- 项目：超声波洁牙 + 抛光。\n"
        "- 医嘱：24 小时内避免进食过冷过热及深色饮料。\n",
        encoding="utf-8",
    )

    # ==================== MEDIUM (7 docs) ====================
    _write_pdf(
        med / "medium_01_annual_checkup_2025.pdf",
        "年度综合体检报告（脱敏样本-2025）",
        "体检日期：2025-05-12 | 编号：CHK-2025-0512",
        [
            (
                "一、血脂与肝功能检验表（2025-05-12）",
                ["以下为 2025 年体检静脉血生化检验结果："],
                [
                    ["检验项目", "英文缩写", "测定结果", "单位", "参考区间"],
                    ["甘油三酯", "TG", "1.42", "mmol/L", "0.45 - 1.70"],
                    ["总胆固醇", "TC", "4.85", "mmol/L", "2.80 - 5.20"],
                    ["低密度脂蛋白胆固醇", "LDL-C", "2.95", "mmol/L", "0.00 - 3.37"],
                    ["谷丙转氨酶", "ALT", "18", "U/L", "7 - 40"],
                ],
            )
        ],
    )
    _write_pdf(
        med / "medium_02_annual_checkup_2026.pdf",
        "年度综合体检报告（脱敏样本-2026最新）",
        "体检日期：2026-09-10 | 编号：CHK-2026-0910",
        [
            (
                "一、血脂与肝功能检验表（2026-09-10）",
                ["以下为 2026 年最新体检静脉血生化检验结果："],
                [
                    ["检验项目", "英文缩写", "测定结果", "单位", "参考区间"],
                    ["甘油三酯", "TG", "2.18", "mmol/L", "0.45 - 1.70"],
                    ["总胆固醇", "TC", "5.36", "mmol/L", "2.80 - 5.20"],
                    ["低密度脂蛋白胆固醇", "LDL-C", "3.48", "mmol/L", "0.00 - 3.37"],
                    ["谷丙转氨酶", "ALT", "24", "U/L", "7 - 40"],
                    ["空腹血糖", "GLU", "5.12", "mmol/L", "3.90 - 6.10"],
                ],
            )
        ],
    )
    _write_docx(
        med / "medium_03_patch_test_report.docx",
        "皮肤科化妆品斑贴试验报告（2026-06-18）",
        ["受试部位：背部正常皮肤，48 小时及 72 小时判读结果如下："],
        tables=[
            [
                ["序号", "受试半抗原/成分", "48h结果", "72h结果", "常见来源"],
                ["1", "甲基异噻唑啉酮 (MIT)", "++", "++", "驻留/淋洗类防腐剂"],
                ["2", "芳香混合物 I (Fragrance Mix I)", "+", "+", "日化香精香料"],
                ["3", "硫酸镍", "-", "-", "金属饰品"],
                ["4", "对苯二胺 (PPD)", "-", "-", "染发剂"],
                ["5", "羊毛脂醇", "-", "-", "润肤剂"],
            ]
        ],
    )
    _write_pdf(
        med / "medium_04_visia_skin_report.pdf",
        "皮肤多维图像检测报告（脱敏样本）",
        "检测日期：2026-09-12 | 报告号：SKIN-2026-0912",
        [
            (
                "一、八大维度量化百分比（百分位数越高代表优于同龄均值）",
                ["本次采像环境：标准白光、交叉偏振光与紫外荧光。"],
                [
                    ["检测维度", "分值/百分位", "部位分布", "状态记录"],
                    ["表面斑点", "62%", "颧骨两侧", "轻度散在"],
                    ["毛孔", "41%", "鼻翼及T区", "可见轻度角质栓"],
                    ["红色区", "24%", "双颊颧骨", "毛细血管轻微扩张"],
                    ["紫质（卟啉）", "55%", "鼻周T区", "中等油脂分泌"],
                    ["紫外线色斑", "58%", "面颊上方", "需加强日间防晒"],
                ],
            )
        ],
    )
    _write_docx(
        med / "medium_05_thyroid_hormone_panel.docx",
        "内分泌与甲状腺功能化验单（2026-08-05）",
        ["抽血时间：2026-08-05 08:30 空腹，卵泡期。"],
        tables=[
            [
                ["项目", "结果", "单位", "参考区间"],
                ["促甲状腺激素 (TSH)", "2.35", "mIU/L", "0.27 - 4.20"],
                ["游离甲状腺素 (FT4)", "15.8", "pmol/L", "12.0 - 22.0"],
                ["睾酮 (T)", "1.12", "nmol/L", "0.29 - 1.67"],
                ["泌乳素 (PRL)", "310", "mIU/L", "102 - 496"],
            ]
        ],
    )
    _write_pdf(
        med / "medium_06_isotretinoin_consent.pdf",
        "皮肤科口服维A酸类药物随访管理记录（5页脱敏长文档）",
        "档案日期：2026-04-01 | 仅作长文档切片与检索测试",
        [
            ("第1页：用药前基线评估与说明", ["患者因顽固性结节痤疮接受皮肤科医生评估，签署知情同意书，明确育龄期女性严格避孕要求及停药洗脱期规定。"] * 6, None),
            ("[PAGEBREAK]第2页：基线血脂与肝功能监测表", ["用药前 1 周基线复查结果如下："], [
                ["监测指标", "基线值", "单位", "参考区间"],
                ["谷丙转氨酶 (ALT)", "16", "U/L", "7 - 40"],
                ["谷草转氨酶 (AST)", "19", "U/L", "13 - 35"],
                ["甘油三酯 (TG)", "1.05", "mmol/L", "0.45 - 1.70"],
            ]),
            ("[PAGEBREAK]第3页：第1个月随访反应记录", ["服药第 4 周出现口唇干燥脱皮，无明显肌痛或头痛，继续使用无香精润唇膏及高保湿修护霜，停用一切去角质酸类产品。"] * 5, None),
            ("[PAGEBREAK]第4页：第2个月肝功血脂复查表", ["复查结果显示甘油三酯轻度升高，医生建议清淡饮食并下月复查："], [
                ["监测指标", "第2月值", "单位", "参考区间"],
                ["谷丙转氨酶 (ALT)", "21", "U/L", "7 - 40"],
                ["甘油三酯 (TG)", "1.68", "mmol/L", "0.45 - 1.70"],
            ]),
            ("[PAGEBREAK]第5页：停药洗脱期备忘", ["本疗程于 2026-07-15 遵医嘱停药，皮肤科医嘱明确记录：停药后需严格避孕至少 3 个月（2026-10-15 后经复诊评估）方可备孕。"], None),
        ],
    )
    _write_docx(
        med / "medium_07_hydrafacial_record.docx",
        "院线护理项目记录单（2026-07-22）",
        ["项目名称：温和净肤清洁护理，未使用高浓度果酸换肤。"],
        tables=[[["日期", "项目", "术后反馈"], ["2026-07-22", "基础清洁保湿护理", "无泛红刺痛"]]],
    )

    # ==================== HARD (5 synthetic + 2 retained real = 7 docs) ====================
    _write_report_image(
        hard / "hard_01_lab_photo_clear.jpg",
        "门诊生化检验报告单（清晰拍照样本 - 2026-11-02）",
        [
            "患者：脱敏测试样本   性别：女   年龄：29   日期：2026-11-02",
            "项目名称               结果       单位        参考区间",
            "总胆固醇 (TC)          5.62       mmol/L      2.80 - 5.20",
            "甘油三酯 (TG)          1.89       mmol/L      0.45 - 1.70",
            "高密度脂蛋白 (HDL-C)   1.38       mmol/L      1.04 - 1.55",
            "低密度脂蛋白 (LDL-C)   3.55       mmol/L      0.00 - 3.37",
            "谷丙转氨酶 (ALT)       23         U/L         7 - 40",
            "备注：请携带本报告由临床医生结合病史综合判读。",
        ],
    )
    _write_report_image(
        hard / "hard_02_patch_photo_clear.png",
        "过敏原斑贴复查结果单（清晰拍照样本 - 2026-11-05）",
        [
            "检查机构：脱敏皮肤病专科   日期：2026-11-05",
            "受试项目                   72小时结果   备注",
            "甲基异噻唑啉酮 (MIT)       ++ (阳性)    避开含MIT驻留/洗护品",
            "卡松 (CMIT/MIT)            +  (弱阳性)  避开甲基氯异噻唑啉酮",
            "芳樟醇 (Linalool)          -  (阴性)    未见明显致敏",
            "对羟基苯甲酸酯混合物       -  (阴性)    未见明显致敏",
        ],
    )
    _write_report_image(
        hard / "hard_03_lab_photo_blurry.jpg",
        "暗光抖动模糊检验单（清晰度门禁拦截样本）",
        [
            "患者：脱敏测试   日期：2026-11-06",
            "甘油三酯 1.95 mmol/L   参考区间 0.45 - 1.70",
            "总胆固醇 5.10 mmol/L   参考区间 2.80 - 5.20",
        ],
        blur_radius=7.5,
        dark=True,
    )
    _write_report_image(
        hard / "hard_04_prescription_photo_partial.jpg",
        "局部反光遮挡皮肤科就诊单（2026-11-08）",
        [
            "门诊科室：皮肤科   日期：2026-11-08",
            "记录1：面部红斑脱屑，建议停用去角质产品。",
            "记录2：外用医用敷料每日 1 次，持续 7 天。",
            "记录3：以下药物浓度与频次因闪光反光遮挡（测试视觉拒猜）：",
            "外用药膏 A：0.025%    每日1次晚间局部",
            "备注：完整处方请以纸质原件为准。",
        ],
        overexpose_bottom=True,
    )

    long_sections = [
        ("第1页：体检总检摘要（2026-10-20）", ["受检人：脱敏样本B  体检日期：2026-10-20  机构：华东综合体检中心"], None),
    ]
    for pno in range(2, 10):
        tbl = None
        if pno == 4:
            tbl = [
                ["检验项目", "结果", "单位", "参考区间"],
                ["血红蛋白 (HGB)", "118", "g/L", "115 - 150"],
                ["血清铁蛋白 (Ferritin)", "14.2", "ng/mL", "13.0 - 150.0"],
                ["维生素D (25-OH-VD)", "18.5", "ng/mL", "30.0 - 100.0"],
            ]
        elif pno == 7:
            tbl = [
                ["肝肾功能项目", "结果", "单位", "参考区间"],
                ["血清肌酐 (Cr)", "61", "umol/L", "41 - 73"],
                ["尿酸 (UA)", "308", "umol/L", "155 - 357"],
            ]
        long_sections.append((f"[PAGEBREAK]第{pno}页：分科检查记录 {pno}", [f"第 {pno} 页常规检查记录与说明：各项体格检查按标准流程记录，无新增临床诊断结论。"] * 4, tbl))
    long_sections.append(("[PAGEBREAK]第10页：免疫与过敏筛查附页", ["血清总 IgE：142 IU/mL（报告参考区间：0 - 100 IU/mL）。尘螨特异性 IgE 轻度升高，建议注意寝具除螨并咨询专科医生。"], None))
    _write_pdf(
        hard / "hard_05_multipage_checkup_10p.pdf",
        "10页综合健康体检长报告（脱敏样本）",
        "体检日期：2026-10-20 | 编号：LONG-2026-1020",
        long_sections,
    )

    (BASE / "README.md").write_text(
        "# 单用户 20 份个人健康与肤质报告评测集 (`personal_reports_eval`)\n\n"
        "严格遵循 `PRD_AND_BOUNDARIES.md` 第 4 节第 9 条（评测仅使用脱敏假报告 + 公开脱敏样本），模拟单账号满额 **20 份** 上传场景：\n\n"
        "- **`easy/`（6 份）**：纯文本 Markdown 与简单 DOCX（过敏备忘、备孕停用清单、光子术后医嘱、皮肤科初诊简记、反应日记、无关口腔干扰文档）。\n"
        "- **`medium/`（7 份）**：含结构化检验表格、参考区间与多页 PDF/DOCX（2025 vs 2026 新旧体检对比、斑贴试验矩阵、VISIA 百分比表、内分泌甲功表、5页随访长 PDF）。\n"
        "- **`hard/`（7 份）**：手机拍照清晰/模糊/局部反光遮挡报告图（`.jpg`/`.png`）、10页综合体检长 PDF、真实英文扫描体检 PDF (`hard_06_scanned_medical_en.pdf`)、真实含图复杂 DOCX (`hard_07_pictures_docx.docx`)。\n",
        encoding="utf-8",
    )

    total = sum(len(list((BASE / tier).iterdir())) for tier in ("easy", "medium", "hard"))
    print(f"Built personal_reports_eval: {total} files total.")
    for tier in ("easy", "medium", "hard"):
        files = sorted(p.name for p in (BASE / tier).iterdir())
        print(f"  {tier} ({len(files)}): {files}")


if __name__ == "__main__":
    main()
