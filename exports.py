"""Render versioned result snapshots without fetching remote resources."""
import io
import os
from xml.sax.saxutils import escape

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image as Figure, Paragraph, SimpleDocTemplate, Spacer

FONT = os.getenv("DI_FONT","C:/Windows/Fonts/msyh.ttc")
TEAL = "#09695F"


def chart(data):
    rows = data["values"]
    h = 140+66*len(rows)
    img = Image.new("RGB",(1200,h),"#F3F8F6")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT,24)
    title = ImageFont.truetype(FONT,31)
    def fit(label,maxwidth,face):
        while label and draw.textlength(label,font=face)>maxwidth:
            label=label[:-2]+"…"
        return label
    draw.text((32,26),fit(data["title"],1110,title),font=title,fill="#123F3A")
    lo = min(0,min(v for _,v in rows))
    hi = max(0,max(v for _,v in rows))
    def x(v):
        return round(362+565*(v-lo)/(hi-lo or 1))
    draw.line((x(0),93,x(0),h-30),fill="#B2CEC6",width=2)
    for i,(label,v) in enumerate(rows):
        y=120+i*66
        draw.text((32,y),fit(label,306,font),anchor="lm",font=font,fill="#284C49")
        if v:
            a,b=sorted((x(0),x(v)))
            draw.rectangle((a,y-13,max(a+1,b),y+13),fill=TEAL if v>0 else "#BA451D")
        draw.text((1160,y),format(v,".10g"),anchor="rm",font=font,fill="#133D39")
    out=io.BytesIO()
    img.save(out,format="PNG")
    return out.getvalue()


def blocks(result):
    report=result["report"]
    yield "title",report["question"]
    if report.get("partial"):
        yield "note","仅展示来源摘录，未完成综合分析。"
    elif report.get("checked"):
        yield "note",f'模型复核通过 {len(report["sections"])} / {report["checked"]} 条结论。请结合原始资料核对。'
    for section in report["sections"]:
        yield "heading",section["title"]
        yield "body",section["body"]+"  "+" ".join(f"[{i}]" for i in section["refs"])
    for name in ("analysis","csv"):
        item=report.get(name)
        if item:
            yield "heading",item["title"]
            yield "note",item["note"]
            yield "chart",chart(item)
            yield "note","  ·  ".join(f"{k} {v:g}" for k,v in item["values"])
    if report.get("gaps"):
        yield "heading","研究局限"
        yield "body",report["gaps"]
    yield "heading","资料来源"
    for s in result["sources"]:
        yield "body",f'[{s["id"]}] {s["title"]}'
        yield "note",s.get("url") or "个人知识库 · 文档片段 "+str(s.get("chunk",""))
    if not report.get("partial") and any(s.get("evidence") for s in report["sections"]):
        yield "heading","原文摘录"
        seen=set()
        for section in report["sections"]:
            for p in section.get("evidence",[]):
                key=(p["source"],p["start"],p["end"])
                if key not in seen:
                    seen.add(key)
                    excerpt=result["sources"][key[0]-1]["text"][key[1]:key[2]]
                    yield "note",f"[{key[0]}] {excerpt}"


def word(result):
    doc=Document()
    doc.core_properties.title=result["report"]["question"][:200]
    for section in doc.sections:
        section.page_width=Cm(21)
        section.page_height=Cm(29.7)
        section.left_margin=section.right_margin=Cm(2.25)
        section.header.paragraphs[0].text="DeepInsight     /     研究报告"
    for role,text in blocks(result):
        if role=="chart":
            doc.add_picture(io.BytesIO(text),width=Cm(16))
            continue
        p=doc.add_paragraph(style={"title":"Title","heading":"Heading 1"}.get(role,"Normal"))
        p.paragraph_format.line_spacing=1.35
        r=p.add_run(text)
        r.font.name="Microsoft YaHei"
        r._element.rPr.rFonts.set(qn("w:eastAsia"),"微软雅黑")
        r.font.size=Pt(dict(title=22,heading=15,body=11,note=9)[role])
        r.font.color.rgb=RGBColor.from_string(dict(title="153A37",heading="09695F",body="213B39",note="506663")[role])
    out=io.BytesIO()
    doc.save(out)
    return out.getvalue()


def pdf(result):
    pdfmetrics.registerFont(TTFont("CJK",FONT))
    out=io.BytesIO()
    doc=SimpleDocTemplate(out,pagesize=A4,leftMargin=52,rightMargin=52,topMargin=68,bottomMargin=50,
                          title=result["report"]["question"])
    story=[]
    for role,text in blocks(result):
        if role=="chart":
            fig=Figure(io.BytesIO(text))
            fig._restrictSize(465,530)
            story.extend([fig,Spacer(1,10)])
            continue
        size=dict(title=22,heading=15,body=11,note=9)[role]
        style=ParagraphStyle(role,fontName="CJK",fontSize=size,leading=size*1.65,wordWrap="CJK",
            textColor=dict(title="#153A37",heading=TEAL,body="#213B39",note="#506663")[role],
            keepWithNext=role in ("heading","title"),spaceBefore=8 if role=="heading" else 0,spaceAfter=8)
        story.append(Paragraph(escape(text).replace("\n","<br/>"),style))
    def decorate(canvas,doc):
        canvas.setFillColor(TEAL)
        canvas.setFont("CJK",9)
        canvas.drawString(54,803,"DeepInsight    /    研究报告")
        canvas.drawRightString(540,27,str(doc.page))
    doc.build(story,onFirstPage=decorate,onLaterPages=decorate)
    return out.getvalue()

