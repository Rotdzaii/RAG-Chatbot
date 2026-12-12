from uuid import UUID

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import ConfigDict, Field
from sqlalchemy.orm import Session

from rag.retrieval import retrieve_chunks
from rag.progress import notify
from rag.question_drafts import live_draft
from rag.source_metadata import RetrievalFilters


class SQLAlchemyVectorRetriever(BaseRetriever):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session: Session
    top_k: int = Field(default=5, ge=1, le=20)
    filters: RetrievalFilters | None = None
    subject_headers: tuple[UUID, ...] | None = None
    declared_field_pattern: str | None = None
    course: str | None = None
    evidence_patterns: tuple[str, ...] = ()
    related_heading: str | None = None

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun,
    ) -> list[Document]:
        notify("retrieval")
        chunks = retrieve_chunks(
            self.session, query, top_k=self.top_k,
            **({"filters": self.filters} if self.filters is not None else {}),
            **({"subject_headers": self.subject_headers} if self.subject_headers is not None else {}),
            **({"declared_field_pattern": self.declared_field_pattern} if self.declared_field_pattern else {}),
            **({"course": self.course} if self.course else {}),
            **({"evidence_patterns": self.evidence_patterns} if self.evidence_patterns else {}),
            **({"related_heading": self.related_heading} if self.related_heading else {}),
        )
        if draft := live_draft():
            draft.found_chunks(chunks)
        return [
            Document(
                page_content=chunk.content,
                metadata={
                    "chunk_id": str(chunk.chunk_id),
                    "document_id": str(chunk.document_id),
                    "filename": chunk.filename,
                    "mime_type": chunk.mime_type,
                    "source_url": chunk.source_url,
                    "source_file_version_id": (
                        str(chunk.source_file_version_id)
                        if chunk.source_file_version_id is not None else None
                    ),
                    "chunk_index": chunk.chunk_index,
                    "page_start": chunk.page_start,
                    "page_end": chunk.page_end,
                    "cosine_distance": float(chunk.cosine_distance),
                },
            )
            for chunk in chunks
        ]
