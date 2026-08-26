import argparse,json
from common import hybrid_search
if __name__=="__main__":
    p=argparse.ArgumentParser(); p.add_argument("query",nargs="+"); p.add_argument("-n","--top-k",type=int); p.add_argument("--json",action="store_true")
    a=p.parse_args(); r,status=hybrid_search(" ".join(a.query),a.top_k,with_status=True)
    if a.json: print(json.dumps({"results":r,"semantic_status":status},indent=2,ensure_ascii=False))
    elif not r: print("No memory matches.")
    else:
        for i,x in enumerate(r,1):
            print(f"\n[{i}] score={x['score']} {x['title']} ({x['speaker']})\n{x['text']}\nsource: {x['source_path']}")
    if not a.json and not status["available"]: print("\n[SEMANTIC]",status["diagnostic"])
