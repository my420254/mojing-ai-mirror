"""Generate realistic multi-page personal medical/skincare PDF and DOCX fixtures."""

from __future__ import annotations

from pathlib import Path

from docx import Document as DocxDocument
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

FIXTURE_DIR = Path("/home/yang/mojing/mojing_agent/eval/fixtures/personal_docs")
WQY_FONT_PATH = "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"


def _register_cn_font() -> str:
    font_name = "WQYZenHei"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, WQY_FONT_PATH, subfontIndex=0))
    return font_name


def _cn_styles(font_name: str) -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "CNTitle",
            parent=base["Title"],
            fontName=font_name,
            fontSize=16,
            leading=22,
            spaceAfter=10,
        ),
        "h2": ParagraphStyle(
            "CNH2",
            parent=base["Heading2"],
            fontName=font_name,
            fontSize=12,
            leading=16,
            spaceBefore=10,
            spaceAfter=6,
        ),
        "body": ParagraphStyle(
            "CNBody",
            parent=base["Normal"],
            fontName=font_name,
            fontSize=10,
            leading=15,
            spaceAfter=6,
        ),
    }


def build_dermatology_pdf(out_path: Path, font_name: str) -> None:
    styles = _cn_styles(font_name)
    doc = SimpleDocTemplate(
        str(out_path), pagesize=A4, title="三甲医院皮肤科门诊病历与斑贴试验报告"
    )
    story = [
        Paragraph("协和系三甲医院皮肤科门诊病历与斑贴过敏原检测报告", styles["title"]),
        Paragraph(
            "患者：林女士 | 病历号：DERM-2026-0814 | 就诊日期：2026-09-12 | 备孕状态：近半年计划备孕",
            styles["body"],
        ),
        Paragraph("一、主诉与皮肤镜检查记录", styles["h2"]),
        Paragraph(
            "主诉：近3个月使用抗衰及美白精华后双颊反复泛红、干燥伴轻度灼热刺痛。皮肤镜提示：双颊角质层偏薄，"
            "表皮屏障受损（TEWL经表皮失水率升高），局部可见浅表毛细血管扩张，下颌偶发炎性丘疹。",
            styles["body"],
        ),
        Paragraph(
            "二、48小时/72小时标准斑贴试验（Patch Test）过敏原检测结果", styles["h2"]
        ),
    ]

    patch_data = [
        [
            "序号",
            "检测半抗原/成分名称",
            "48h 读数",
            "72h 最终判读",
            "临床意义与常见来源",
        ],
        [
            "1",
            "甲基异噻唑啉酮 (MIT)",
            "++",
            "+++ (强阳性)",
            "强致敏防腐剂，常见于廉价面膜/洗护",
        ],
        ["2", "卡松 (MIT/CMIT 混合物)", "+", "++ (阳性)", "严禁驻留型护肤品使用"],
        [
            "3",
            "香料混合物 II (Fragrance Mix II)",
            "+",
            "++ (阳性)",
            "避免高香精浓度配方",
        ],
        ["4", "硫酸镍", "-", "+ (弱阳性)", "避免金属饰品长期接触"],
        ["5", "对苯二胺 (PPD)", "-", "- (阴性)", "未见明显致敏反应"],
        ["6", "尼泊金酯混合物", "-", "- (阴性)", "常规浓度耐受"],
    ]
    tbl = Table(patch_data, colWidths=[35, 130, 55, 85, 165])
    tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF5")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(tbl)
    story.append(PageBreak())
    story.append(Paragraph("三、皮肤科专科医嘱与用药禁忌红线", styles["h2"]))
    story.append(
        Paragraph(
            "1. 防腐剂禁忌：明确对 MIT（+++ 强阳性）及 CMIT（++ 阳性）致敏，日常洁面、水乳、精华及面膜必须严格规避含 MIT/CMIT 成分产品。<br/>"
            "2. 备孕期红线：患者近期有备孕计划，严格禁用口服异维A酸及外用高浓度维A酸/视黄醇（A醇）、高浓度水杨酸全身大面积涂抹。<br/>"
            "3. 屏障修护方案：优先使用无香精、含神经酰胺及角鲨烷的温和修护霜，暂缓高浓度原型维C（pH<3.5）与高浓度果酸叠加。",
            styles["body"],
        )
    )
    doc.build(story)


def build_checkup_pdf(out_path: Path, font_name: str) -> None:
    styles = _cn_styles(font_name)
    doc = SimpleDocTemplate(
        str(out_path), pagesize=A4, title="2026年度综合体检报告_肝肾功与激素六项"
    )
    story = [
        Paragraph("2026年度综合健康体检报告（肝肾功能与性激素专项）", styles["title"]),
        Paragraph(
            "体检编号：PE-2026-1028 | 体检日期：2026-10-28 | 受检人：林女士",
            styles["body"],
        ),
        Paragraph("一、肝肾功能生化检验单", styles["h2"]),
    ]

    liver_data = [
        ["检验项目", "英文缩写", "测定结果", "单位", "参考区间", "异常提示"],
        ["丙氨酸氨基转移酶", "ALT", "68", "U/L", "7 - 40", "↑ 偏高"],
        ["天门冬氨酸氨基转移酶", "AST", "52", "U/L", "13 - 35", "↑ 偏高"],
        ["总胆红素", "T-Bil", "18.2", "umol/L", "3.4 - 20.5", "正常"],
        ["血清肌酐", "Cr", "62", "umol/L", "41 - 73", "正常"],
        ["尿素氮", "BUN", "4.8", "mmol/L", "2.6 - 7.5", "正常"],
    ]
    tbl1 = Table(liver_data, colWidths=[110, 60, 55, 55, 95, 75])
    # Borderless / horizontal-rule medical lab style to test layout robustness
    tbl1.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("LINEABOVE", (0, 0), (-1, 0), 1.0, colors.black),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
                ("LINEBELOW", (0, -1), (-1, -1), 1.0, colors.black),
            ]
        )
    )
    story.append(tbl1)
    story.append(PageBreak())
    story.append(Paragraph("二、女性性激素六项检验结果（卵泡期）", styles["h2"]))

    hormone_data = [
        ["检验项目", "英文缩写", "测定结果", "单位", "参考区间", "异常提示"],
        ["睾酮", "Testosterone", "2.45", "nmol/L", "0.29 - 1.67", "↑ 偏高"],
        ["雌二醇", "E2", "165.0", "pmol/L", "71.6 - 529.2", "正常"],
        ["促卵泡生成素", "FSH", "6.4", "IU/L", "3.5 - 12.5", "正常"],
        ["促黄体生成素", "LH", "11.2", "IU/L", "2.4 - 12.6", "正常"],
    ]
    tbl2 = Table(hormone_data, colWidths=[110, 75, 55, 55, 95, 65])
    tbl2.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_name),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F2F4F8")),
            ]
        )
    )
    story.append(tbl2)
    story.append(Spacer(1, 10))
    story.append(Paragraph("三、总检医师综合建议", styles["h2"]))
    story.append(
        Paragraph(
            "1. 肝酶轻度升高（ALT 68 U/L ↑、AST 52 U/L ↑）：建议4周后复查肝功；肝酶未恢复正常前，"
            "禁用具有潜在肝毒性的口服药物（如口服异维A酸或大剂量烟酰胺片）。<br/>"
            "2. 睾酮轻度升高（2.45 nmol/L ↑）：提示可能存在高雄激素相关下颌痤疮及皮脂分泌旺盛倾向，建议内分泌科随访。",
            styles["body"],
        )
    )
    doc.build(story)


def build_aesthetic_docx(out_path: Path) -> None:
    doc = DocxDocument()
    doc.add_heading("个人医美项目与术后修护记录", level=1)
    doc.add_paragraph("记录人：林女士 | 更新日期：2026-11-05")

    doc.add_heading("一、2026年光电与刷酸治疗排期表", level=2)
    rows = [
        ["日期", "项目名称", "能量/浓度参数", "术后反应", "医生交代注意事项"],
        [
            "2026-08-20",
            "30% 超分子水杨酸焕肤",
            "停留4分钟",
            "下颌轻微脱屑3天",
            "术后2周停用所有酸类与A醇",
        ],
        [
            "2026-10-15",
            "M22 光子嫩肤 (IPL)",
            "590nm+640nm 双波段",
            "次日轻微潮红",
            "术后7天仅用医用敷料与物理防晒",
        ],
        [
            "2026-11-03",
            "M22 光子嫩肤第二次",
            "560nm 嫩肤模式",
            "局部轻微结痂",
            "结痂脱落前严禁使用去角质、果酸、原型VC",
        ],
    ]
    tbl = doc.add_table(rows=len(rows), cols=5)
    tbl.style = "Table Grid"
    for r_idx, row in enumerate(rows):
        for c_idx, val in enumerate(row):
            tbl.cell(r_idx, c_idx).text = val

    doc.add_heading("二、术后修护期当前停用与保留清单", level=2)
    doc.add_paragraph(
        "根据2026-11-03第二次光子嫩肤术后医嘱：2026-11-10之前属于术后7天黄金修护期，"
        "需暂停使用家里柜子里的2%水杨酸棉片与15%原型维C精华，仅保留神经酰胺修护乳与物理防晒霜。"
    )
    doc.save(str(out_path))


def generate_all(output_dir: Path = FIXTURE_DIR) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    font_name = _register_cn_font()
    p1 = output_dir / "三甲医院皮肤科病历与斑贴过敏原检测报告.pdf"
    p2 = output_dir / "2026年度综合体检报告_肝肾功与激素六项.pdf"
    p3 = output_dir / "个人医美项目与术后修护记录.docx"
    build_dermatology_pdf(p1, font_name)
    build_checkup_pdf(p2, font_name)
    build_aesthetic_docx(p3)
    return [p1, p2, p3]


if __name__ == "__main__":
    paths = generate_all()
    for p in paths:
        print(f"Generated: {p} ({p.stat().st_size} bytes)")
