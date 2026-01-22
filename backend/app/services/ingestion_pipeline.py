import hashlib
import logging
import time
from datetime import datetime
from typing import Optional

from app.database import SessionLocal
from app.models.document import Document, DocumentChunk
from app.models.ingestion_state import IngestionState
from app.services.langchain_rag import index_document
from app.services.pdf_processor import pdf_processor

logger = logging.getLogger(__name__)


def _hash_file(path: str) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _get_state(db, document_id: int) -> IngestionState:
    state = db.query(IngestionState).filter(IngestionState.document_id == document_id).first()
    if not state:
        state = IngestionState(document_id=document_id, status="pending")
        db.add(state)
        db.commit()
        db.refresh(state)
    return state


def _update_state(
    db,
    state: IngestionState,
    status: str,
    step: Optional[str] = None,
    error: Optional[str] = None,
    finished: bool = False,
    content_hash: Optional[str] = None
) -> None:
    state.status = status
    if step is not None:
        state.step = step
    if error is not None:
        state.error = error
    if content_hash is not None:
        state.content_hash = content_hash
    if status == "processing" and state.started_at is None:
        state.started_at = datetime.utcnow()
    if finished:
        state.finished_at = datetime.utcnow()
    db.commit()


def process_document(document_id: int, user_id: int) -> None:
    db = SessionLocal()
    start_time = time.time()

    try:
        document = db.query(Document).filter(Document.id == document_id).first()
        if not document:
            logger.error(f"Document {document_id} not found")
            return

        state = _get_state(db, document_id)
        content_hash = _hash_file(document.file_path)

        if (
            state.status == "ready"
            and state.content_hash == content_hash
            and document.status == "ready"
            and document.embeddings_created_at is not None
        ):
            logger.info(f"[INGESTION] Skipping reindex for document {document_id} (unchanged)")
            _update_state(db, state, "ready", step="skipped", finished=True, content_hash=content_hash)
            return

        if state.status == "processing":
            logger.info(f"[INGESTION] Document {document_id} already processing")
            return

        document.status = "processing"
        document.processing_error = None
        db.commit()

        _update_state(db, state, "processing", step="extracting", content_hash=content_hash)
        full_text, page_parts = pdf_processor.extract_text_from_pdf(document.file_path)

        _update_state(db, state, "processing", step="chunking")
        chunks = pdf_processor.chunk_text(full_text, page_parts)
        if not chunks:
            raise ValueError("No chunks created during ingestion")

        _update_state(db, state, "processing", step="persisting")
        db_chunks = []
        char_position = 0
        for chunk_index, (chunk_text, page_number) in enumerate(chunks):
            token_count = pdf_processor.estimate_tokens(chunk_text)
            content_hash_chunk = hashlib.md5(chunk_text.encode()).hexdigest()
            db_chunks.append(
                DocumentChunk(
                    document_id=document.id,
                    chunk_index=chunk_index,
                    content=chunk_text,
                    page_number=page_number,
                    token_count=token_count,
                    content_hash=content_hash_chunk,
                    char_start=char_position,
                    char_end=char_position + len(chunk_text)
                )
            )
            char_position += len(chunk_text)

        db.query(DocumentChunk).filter(DocumentChunk.document_id == document_id).delete()
        db.bulk_save_objects(db_chunks)
        db.commit()

        _update_state(db, state, "processing", step="embedding")
        chunks_db = db.query(DocumentChunk).filter(
            DocumentChunk.document_id == document_id
        ).order_by(DocumentChunk.chunk_index).all()

        texts = []
        metadata_list = []
        for chunk in chunks_db:
            texts.append(chunk.content)
            metadata_list.append({
                "chunk_id": chunk.id,
                "document_id": document_id,
                "chunk_index": chunk.chunk_index,
                "page_number": chunk.page_number,
                "token_count": chunk.token_count,
                "char_start": chunk.char_start,
                "char_end": chunk.char_end,
                "text": chunk.content,
                "text_preview": chunk.content[:200] + "..." if len(chunk.content) > 200 else chunk.content
            })

        _update_state(db, state, "processing", step="indexing")
        index_document(document_id, texts, metadata_list)

        document.status = "ready"
        document.is_processed = True
        document.processed_at = datetime.utcnow()
        document.embeddings_created_at = datetime.utcnow()
        db.commit()

        _update_state(db, state, "ready", step="complete", finished=True, content_hash=content_hash)

        total_time = time.time() - start_time
        logger.info(
            f"[INGESTION COMPLETE] Document {document_id} ready | {len(chunks_db)} chunks | {total_time:.2f}s"
        )
    except Exception as exc:
        logger.error(f"[INGESTION ERROR] Document {document_id}: {exc}", exc_info=True)
        try:
            document = db.query(Document).filter(Document.id == document_id).first()
            if document:
                document.status = "failed"
                document.processing_error = str(exc)
                db.commit()
        except Exception:
            db.rollback()

        try:
            state = _get_state(db, document_id)
            _update_state(db, state, "failed", step="error", error=str(exc), finished=True)
        except Exception:
            db.rollback()
    finally:
        db.close()
