from langchain_core.documents import Document

from app.vector_store.vector_store import COLLECTION, filters


class Retriever:
    def __init__(self, client, embedder):
        self.client = client
        self.embedder = embedder

    def retrieve(
        self,
        query,
        project_id,
        generation,
        top_k=5,
        file_name=None,
        file_path=None,
        language=None,
        symbol_name=None,
    ):
        scope = filters(
            project_id=project_id,
            generation=generation,
            file_name=file_name,
            file_path=file_path,
            language=language,
            symbols=symbol_name,
        )
        results = self.client.query_points(
            COLLECTION,
            query=list(self.embedder.embed_query(query)),
            query_filter=scope,
            limit=top_k,
        ).points
        return [
            Document(
                page_content=r.payload["code"],
                metadata={k: v for k, v in r.payload.items() if k != "code"},
            )
            for r in results
        ]
