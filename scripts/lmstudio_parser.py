from __future__ import annotations
import json
from pathlib import Path

def _text(content):
    parts=[]
    if isinstance(content,str): return content
    if isinstance(content,list):
        for x in content:
            if isinstance(x,str): parts.append(x)
            elif isinstance(x,dict) and isinstance(x.get("text"),str): parts.append(x["text"])
    elif isinstance(content,dict) and isinstance(content.get("text"),str):
        parts.append(content["text"])
    return "\n".join(parts).strip()

def _version(message):
    vs=message.get("versions")
    if isinstance(vs,list) and vs:
        try: i=int(message.get("currentlySelected",0))
        except Exception: i=0
        if i<0 or i>=len(vs): i=0
        if isinstance(vs[i],dict): return vs[i]
    return message

def _multistep(v):
    out=[]
    for step in v.get("steps",[]) if isinstance(v.get("steps"),list) else []:
        if not isinstance(step,dict): continue
        style=step.get("style")
        if isinstance(style,dict) and style.get("type")=="thinking": continue
        t=_text(step.get("content"))
        if t: out.append(t)
    return "\n".join(out).strip()

def parse_conversation(path: Path):
    data=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data,dict): raise ValueError("root is not object")
    title=data.get("name") or data.get("title") or path.stem
    cid=str(data.get("id") or data.get("conversationId") or path.stem)
    created=data.get("createdAt") or data.get("created_at") or ""
    msgs=data.get("messages")
    if not isinstance(msgs,list): raise ValueError("No messages[] array")
    turns=[]
    for i,m in enumerate(msgs):
        if not isinstance(m,dict): continue
        v=_version(m); role=v.get("role") or m.get("role") or "unknown"
        text=_multistep(v) if (v.get("type")=="multiStep" or isinstance(v.get("steps"),list)) else _text(v.get("content"))
        if not text: text=_text(m.get("content"))
        if not text.strip(): continue
        ts=m.get("createdAt") or m.get("timestamp") or v.get("createdAt") or created or ""
        turns.append(dict(message_index=i,speaker=str(role),timestamp=str(ts),text=text.strip()))
    return dict(conversation_id=cid,title=str(title),created_at=str(created)), turns

def conversation_files(folder: Path):
    if not folder.exists(): return []
    preferred=list(folder.rglob("*.conversation.json"))
    return sorted(preferred if preferred else folder.rglob("*.json"))
