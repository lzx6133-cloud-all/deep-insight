"""Local document snapshots, ranked retrieval and explicit user memory."""
import hashlib
import io
import json
import os
import zipfile
from collections import Counter
from pathlib import Path

import httpx
from docx import Document
from pypdf import PdfReader

from evidence import bm25, passages, terms
from research import ResearchError


def init(c):
    c.execute("CREATE EXTENSION IF NOT EXISTS vector")
    c.execute("""CREATE TABLE IF NOT EXISTS documents (
        id text PRIMARY KEY, name text NOT NULL, created timestamptz DEFAULT now())""")
    c.execute("""CREATE TABLE IF NOT EXISTS chunks (
        id bigserial PRIMARY KEY, doc text REFERENCES documents(id) ON DELETE CASCADE,
        location text NOT NULL, body text NOT NULL, embedding vector(1024) NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS memories (
        id bigserial PRIMARY KEY, kind text NOT NULL, label text NOT NULL, body text NOT NULL,
        updated timestamptz DEFAULT now(), expires timestamptz, revision int DEFAULT 1,
        UNIQUE(kind,label))""")


def parse(name, raw):
    suffix = Path(name).suffix.lower()
    if not raw or len(raw)>10*1024*1024 or suffix not in (".pdf",".docx"):
        raise ValueError("请上传不超过 10 MB 的 PDF 或 DOCX。")
    stream = io.BytesIO(raw)
    try:
        if suffix==".pdf":
            pdf = PdfReader(stream)
            if pdf.is_encrypted or len(pdf.pages)>100:
                raise ValueError()
            blocks = [(f"第 {i} 页", p.extract_text() or "") for i,p in enumerate(pdf.pages,1)]
        else:
            with zipfile.ZipFile(stream) as archive:
                if sum(z.file_size for z in archive.infolist())>40*1024*1024:
                    raise ValueError()
            doc = Document(stream)
            blocks = [(f"段落 {i}", p.text) for i,p in enumerate(doc.paragraphs,1)]
            for i,table in enumerate(doc.tables,1):
                blocks.extend((f"表 {i} 行 {j}", " | ".join(cell.text for cell in row.cells))
                              for j,row in enumerate(table.rows,1))
    except Exception as exc:
        raise ValueError("文件无法解析，请检查格式、加密状态或页数（上限 100 页）。") from exc
    chunks = []
    group, label = "", ""
    for loc,body in blocks+[("", "")]:
        text = " ".join(body.replace("\x00","").split())
        if group and (not loc or suffix==".pdf" or len(group)+len(text)>420 or loc.startswith("表")):
            chunks.extend((label,p["text"]) for p in passages(dict(id=0,text=group)))
            group = ""
        if text:
            if not group:
                label = loc
            elif loc.startswith("段落"):
                label = label.split("–")[0]+"–"+loc.split()[-1]
            group = (group+" "+text).strip()
    if not chunks:
        raise ValueError("未提取到文字，扫描件请先做 OCR。")
    if len(chunks)>160:
        raise ValueError("超过 160 个片段，请拆分文档。")
    return chunks


def request(path, payload):
    key = os.getenv("DASHSCOPE_API_KEY")
    if not key:
        raise ResearchError("请配置 DASHSCOPE_API_KEY")
    response = httpx.post("https://dashscope.aliyuncs.com/"+path, json=payload,
                          headers={"Authorization":"Bearer "+key}, timeout=40)
    response.raise_for_status()
    return response.json()


def embed(texts):
    result = request("compatible-mode/v1/embeddings",
                     dict(model="text-embedding-v4", input=texts, dimensions=1024))
    vecs = [v["embedding"] for v in sorted(result["data"], key=lambda x:x["index"])]
    if len(vecs)!=len(texts) or any(len(v)!=1024 for v in vecs):
        raise ResearchError("向量服务响应异常")
    return vecs


def ingest(db, name, raw):
    key = hashlib.sha256(raw).hexdigest()
    with db() as c:
        if c.execute("SELECT 1 FROM documents WHERE id=%s",(key,)).fetchone():
            return dict(id=key,duplicate=True)
    blocks = parse(name,raw)
    vectors = []
    for i in range(0,len(blocks),10):
        vectors.extend(embed([text for _,text in blocks[i:i+10]]))
    with db() as c:
        if not c.execute("INSERT INTO documents(id,name) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                         (key,name)).fetchone():
            return dict(id=key,duplicate=True)
        with c.cursor() as cur:
            cur.executemany("INSERT INTO chunks(doc,location,body,embedding) VALUES(%s,%s,%s,%s::vector)",
                            [(key,loc,text,json.dumps(v)) for (loc,text),v in zip(blocks,vectors)])
    return dict(id=key,chunks=len(blocks),duplicate=False)


def fuse(*lists):
    scores = Counter()
    for ranking in lists:
        for rank,key in enumerate(ranking,1):
            scores[key] += 1/(60+rank)
    return scores.most_common(12)


def search(db, query):
    vector = embed([query])[0]
    with db() as c:
        rows = c.execute("""SELECT c.id,c.doc,d.name,c.location,c.body AS text,
             c.embedding <=> %s::vector AS distance FROM chunks c JOIN documents d ON d.id=c.doc
             ORDER BY distance,c.id""",(json.dumps(vector),)).fetchall()
    if not rows:
        return [],"知识库为空"
    _, scores = bm25(rows,query)
    lexical = [rows[i]["id"] for i in sorted(range(len(rows)),key=scores.__getitem__,reverse=True)
               if scores[i]>0][:20]
    by_id = {r["id"]:r for r in rows}
    candidates = [dict(by_id[i],rrf=score) for i,score in fuse(lexical,list(by_id)[:20])]
    try:
        result = request("api/v1/services/rerank/text-rerank/text-rerank",
                         dict(model="gte-rerank-v2",input=dict(query=query,documents=[r["text"] for r in candidates]),
                              parameters=dict(top_n=min(5,len(candidates)))))
        ranked = [dict(candidates[r["index"]],score=r["relevance_score"])
                  for r in result["output"]["results"] if r["relevance_score"]>=0.01]
        return ranked,"BM25 + 向量 · RRF 融合 · GTE 精排"
    except (httpx.HTTPError,KeyError,ValueError,IndexError,TypeError):
        return candidates[:5],"精排不可用，已回退到 RRF 融合排序"


def remember(c,kind,label,body,days):
    return c.execute("""INSERT INTO memories(kind,label,body,expires)
        VALUES(%s,%s,%s,now()+%s*interval '1 day')
        ON CONFLICT(kind,label) DO UPDATE SET body=excluded.body,expires=excluded.expires,
        revision=memories.revision+1,updated=now() RETURNING id,revision""",
        (kind,label,body,days)).fetchone()


def recall(c,question):
    rows = c.execute("""SELECT kind,label,body FROM memories WHERE expires IS NULL OR expires>now()
                        ORDER BY updated DESC""").fetchall()
    prefs = [r for r in rows if r["kind"]=="preference"][:5]
    keys = set(terms(question))
    ranked = [(len(keys.intersection(terms(r["label"]+" "+r["body"]))),r)
              for r in rows if r["kind"]=="experience"]
    return prefs+[r for n,r in sorted(ranked,key=lambda p:-p[0]) if n][:3]

