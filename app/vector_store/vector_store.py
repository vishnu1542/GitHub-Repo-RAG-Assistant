import logging
import os
from functools import lru_cache
from uuid import NAMESPACE_URL, uuid4, uuid5

from qdrant_client import QdrantClient
from qdrant_client import models as m

log = logging.getLogger(__name__)
COLLECTION = "github_code"


def filters(**fields):
    return m.Filter(
        must=[
            m.FieldCondition(key=k, match=m.MatchValue(value=v))
            for k, v in fields.items()
            if v is not None
        ]
    )


@lru_cache
def store():
    url = os.getenv("QDRANT_URL") or os.getenv("Qdrant_URL")
    if not url and os.getenv("QDRANT_PATH"):
        return VectorStore(QdrantClient(path=os.environ["QDRANT_PATH"]))
    if not url:
        raise RuntimeError("Missing QDRANT_URL")
    return VectorStore(
        QdrantClient(
            url=url,
            api_key=os.getenv("QDRANT_API_KEY") or os.getenv("Qdrant_API_KEY"),
            timeout=45,
        )
    )


class VectorStore:
    def __init__(self, client):
        self.client = client
        if not client.collection_exists(COLLECTION):
            client.create_collection(
                COLLECTION,
                vectors_config=m.VectorParams(size=384, distance=m.Distance.COSINE),
            )
        info = client.get_collection(COLLECTION)
        config = info.config.params.vectors
        if (
            not isinstance(config, m.VectorParams)
            or config.size != 384
            or config.distance != m.Distance.COSINE
        ):
            raise RuntimeError(
                "github_code requires unnamed 384-dimensional cosine vectors"
            )
        for field in (
            "project_id",
            "generation",
            "language",
            "file_name",
            "file_path",
            "symbols",
        ):
            if field not in info.payload_schema:
                client.create_payload_index(
                    COLLECTION,
                    field,
                    field_schema=m.PayloadSchemaType.KEYWORD,
                    wait=True,
                )

    @staticmethod
    def pointer(project):
        return str(uuid5(NAMESPACE_URL, "github_code/active/" + project))

    def current(self, project):
        points = self.client.retrieve(
            COLLECTION, [self.pointer(project)], with_payload=True
        )
        return points[0].payload if points else None

    def discard(self, project, generation):
        try:
            self.client.delete(
                COLLECTION,
                points_selector=filters(project_id=project, generation=generation),
                wait=True,
            )
        except Exception:
            log.exception("Could not clean inactive generation %s", generation)

    def publish(self, project, revision, documents, embedder):
        if not documents:
            raise ValueError("No indexable files found.")
        old = self.current(project)
        generation = str(uuid4())
        batch = max(1, int(os.getenv("EMBED_BATCH_SIZE", "24")))
        try:
            for offset in range(0, len(documents), batch):
                group = documents[offset : offset + batch]
                vectors = embedder.embed_documents(group)
                points = [
                    m.PointStruct(
                        id=str(uuid4()),
                        vector=list(vec),
                        payload={
                            **doc.metadata,
                            **revision,
                            "project_id": project,
                            "generation": generation,
                            "code": doc.page_content,
                        },
                    )
                    for doc, vec in zip(group, vectors, strict=True)
                ]
                self.client.upsert(COLLECTION, points=points, wait=True)
            count = self.client.count(
                COLLECTION,
                count_filter=filters(project_id=project, generation=generation),
                exact=True,
            )
            if count.count != len(documents):
                raise RuntimeError("Incomplete generation")
        except Exception:
            self.discard(project, generation)
            raise
        # A timeout here has an unknown outcome. Never delete the staged
        # generation after attempting to publish its pointer.
        pointer = m.PointStruct(
            id=self.pointer(project),
            vector=[0.0] * 384,
            payload={
                **revision,
                "active": generation,
                "chunks": len(documents),
                "repository": project,
            },
        )
        self.client.upsert(COLLECTION, points=[pointer], wait=True)
        if old:
            self.discard(project, old["active"])
