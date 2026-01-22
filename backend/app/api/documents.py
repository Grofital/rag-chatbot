from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Form
from sqlalchemy.orm import Session
from typing import List, Optional
import os
from datetime import datetime

from app.database import get_db
from app.models.document import Document, DocumentChunk
from app.models.ingestion_state import IngestionState
from app.models.user import User, UserRole
from app.schemas.document import (
    Document as DocumentSchema,
    DocumentUpdate,
    DocumentWithChunks,
    UploadResponse
)
from app.auth.dependencies import require_admin, require_user
from app.services.pdf_processor import pdf_processor
from app.utils import create_response, get_logger
from app.services.langchain_rag import get_vector_store_stats
from app.services.ingestion_pipeline import process_document

router = APIRouter(prefix="/documents", tags=["documents"])
logger = get_logger(__name__)

# =========================================================
# BACKGROUND AUTO-PROCESSING TASK
# (Used by background_task_manager)
# =========================================================

async def auto_process_document(document_id: int, user_id: int):
    """Auto-process document after upload (runs in background)"""
    logger.info(f"Starting auto-processing for document {document_id}")
    process_document(document_id, user_id)

# =========================================================
# UPLOAD DOCUMENT (BACKGROUND MANAGER ENABLED)
# =========================================================

@router.post("/upload", response_model=UploadResponse)
async def upload_document(
    file: UploadFile = File(..., description="PDF file to upload"),
    title: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    is_public: bool = Form(True),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """Upload a PDF document with auto-processing"""

    # ---- Validation ----
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PDF files are allowed"
        )

    file.file.seek(0, os.SEEK_END)
    file_size = file.file.tell()
    file.file.seek(0)

    if file_size > 50 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File size exceeds 50MB limit"
        )

    try:
        # ---- Save file ----
        unique_filename, file_path, saved_file_size = (
            pdf_processor.save_uploaded_file(file.file, file.filename)
        )

        db_document = Document(
            filename=unique_filename,
            original_filename=file.filename,
            file_path=file_path,
            file_size=saved_file_size,
            title=title or os.path.splitext(file.filename)[0],
            description=description,
            is_public=is_public,
            is_processed=False,
            status="pending",  # Start as pending
            uploaded_by_id=current_user.id
        )

        db.add(db_document)
        db.commit()
        db.refresh(db_document)

        logger.info(
            f"Document uploaded by {current_user.username}: {db_document.filename} [ID: {db_document.id}]"
        )

        # 🔥 START AUTO-PROCESSING USING BACKGROUND MANAGER (returns immediately)
        from app.services.background_tasks import background_task_manager
        background_task_manager.start_processing(
            db_document.id,
            current_user.id
        )

        return UploadResponse(
            success=True,
            message="Document uploaded successfully. Processing started in background.",
            document_id=db_document.id,
            filename=db_document.original_filename,
            file_size=db_document.file_size
        )

    except Exception as e:
        logger.error(f"Error uploading document: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error uploading document"
        )

# =========================================================
# DOCUMENT PROCESSING STATUS
# =========================================================

@router.get("/{document_id}/status")
async def get_document_status(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    """Get document processing status"""

    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    # Permissions
    if not document.is_public and current_user.role == UserRole.USER:
        raise HTTPException(status_code=403, detail="Access denied")

    if (
        not document.is_public
        and current_user.role == UserRole.ADMIN
        and document.uploaded_by_id != current_user.id
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    chunk_count = db.query(DocumentChunk).filter(
        DocumentChunk.document_id == document_id
    ).count()

    vector_stats = None
    ingestion_state = None
    if document.embeddings_created_at:
        try:
            vector_stats = get_vector_store_stats(document_id)
        except Exception:
            pass
    state = db.query(IngestionState).filter(IngestionState.document_id == document_id).first()
    if state:
        ingestion_state = {
            "status": state.status,
            "step": state.step,
            "error": state.error,
            "started_at": state.started_at.isoformat() if state.started_at else None,
            "finished_at": state.finished_at.isoformat() if state.finished_at else None
        }

    status_label = (
        "ready"
        if document.embeddings_created_at
        else "processing"
        if document.is_processed
        else "uploaded"
    )

    return {
        "success": True,
        "data": {
            "document_id": document.id,
            "title": document.title,
            "is_processed": document.is_processed,
            "processed_at": document.processed_at.isoformat()
            if document.processed_at else None,
            "embeddings_created_at": document.embeddings_created_at.isoformat()
            if document.embeddings_created_at else None,
            "chunk_count": chunk_count,
            "vector_stats": vector_stats,
            "status": status_label,
            "ingestion": ingestion_state
        }
    }

# =========================================================
# GET DOCUMENTS
# =========================================================

@router.get("", response_model=List[DocumentSchema])
async def get_documents(
    skip: int = 0,
    limit: int = 100,
    is_public: Optional[bool] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    query = db.query(Document)

    if is_public is not None:
        query = query.filter(Document.is_public == is_public)

    if current_user.role == UserRole.USER:
        query = query.filter(Document.is_public == True)
    elif current_user.role == UserRole.ADMIN:
        query = query.filter(
            (Document.is_public == True) |
            (Document.uploaded_by_id == current_user.id)
        )

    documents = query.offset(skip).limit(limit).all()

    result = []
    for doc in documents:
        schema = DocumentSchema.from_orm(doc)
        schema.uploaded_by_username = doc.uploaded_by.username
        result.append(schema)

    return result

# =========================================================
# GET DOCUMENT WITH CHUNKS
# =========================================================

@router.get("/{document_id}", response_model=DocumentWithChunks)
async def get_document(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    if not document.is_public and current_user.role == UserRole.USER:
        raise HTTPException(status_code=403, detail="Access denied")

    chunks = db.query(DocumentChunk).filter(
        DocumentChunk.document_id == document_id
    ).order_by(DocumentChunk.chunk_index).all()

    schema = DocumentWithChunks.from_orm(document)
    schema.uploaded_by_username = document.uploaded_by.username
    schema.chunks = chunks
    return schema

# =========================================================
# DELETE DOCUMENT
# =========================================================

@router.delete("/{document_id}")
async def delete_document(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    if current_user.role == UserRole.ADMIN and document.uploaded_by_id != current_user.id:
        raise HTTPException(status_code=403, detail="Permission denied")

    try:
        if os.path.exists(document.file_path):
            os.remove(document.file_path)
    except Exception:
        logger.warning("File deletion failed")

    db.delete(document)
    db.commit()

    return create_response(success=True, message="Document deleted successfully")


# =========================================================
# RETRY INGESTION
# =========================================================

@router.post("/{document_id}/retry-ingestion")
async def retry_ingestion(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """Retry ingestion for a document without re-uploading"""
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    if current_user.role == UserRole.ADMIN and document.uploaded_by_id != current_user.id:
        raise HTTPException(status_code=403, detail="Permission denied")

    document.status = "processing"
    document.processing_error = None
    db.commit()

    from app.services.background_tasks import background_task_manager
    background_task_manager.start_processing(document.id, current_user.id)

    return create_response(success=True, message="Ingestion retry started")
