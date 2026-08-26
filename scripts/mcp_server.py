import json
from fastmcp import FastMCP
from common import hybrid_search

mcp=FastMCP("LM Studio Memory Matrix",
    instructions="Searches prior LM Studio conversation memory.")

@mcp.tool
def search_memory(query: str, top_k: int = 8) -> str:
    """Search prior LM Studio chats using hybrid semantic and keyword retrieval."""
    results, semantic_status = hybrid_search(
        query,max(1,min(int(top_k),20)),with_status=True)
    return json.dumps({"results": results, "semantic_status": semantic_status},
                      ensure_ascii=False,indent=2)

if __name__=="__main__":
    mcp.run()
