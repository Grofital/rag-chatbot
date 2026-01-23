from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from typing import Optional, AsyncGenerator, List
import json
import time
import asyncio
import logging

from app.database import get_db
from app.models.document import Document, DocumentChunk
from app.models.ingestion_state import IngestionState
from sqlalchemy import func
from app.models.user import User, UserRole
from app.schemas.chat import ChatRequest, ChatResponse
from app.auth.dependencies import require_user
from app.services.chat_service import chat_service
from app.services.chat_persistence import chat_persistence
from app.config import settings
from app.utils import get_logger

router = APIRouter(prefix="/chat", tags=["chat"])
logger = get_logger(__name__)


# ======================================================================
# HELPER: SSE Event formatter
# ======================================================================
def format_sse_event(event_type: str, data: any, event_id: str = None) -> str:
    """Format a message as SSE (Server-Sent Events)"""
    lines = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_type}")
    lines.append(f"data: {json.dumps(data)}")
    lines.append("")  # blank line to terminate event
    return "\n".join(lines)


# ======================================================================
# QUERY PIPELINE (B1-B7): Chat streaming with proper RAG
# ======================================================================

async def stream_chat_response(
    document_id: int,
    query: str,
    current_user: User,
    db: Session
) -> AsyncGenerator[str, None]:
    """
    Query Pipeline (B1-B7):
    - B1: Auth + input validation (done by FastAPI)
    - B2: Query embedding (retriever)
    - B3: Retrieval (semantic search)
    - B4: Context assembly
    - B5: Generate answer (LLM)
    - B6: Streaming response back to UI
    - B7: Store chat history
    """
    
    event_id_counter = 0
    
    try:
        # ======= B1: Auth + validation (already done by dependencies) =======
        logger.info(f"[B1] Chat request from {current_user.username} | Doc: {document_id} | Query: {query[:60]}...")
        
        # ======= B2: Query embedding (handled by LangChain retriever) =======
        logger.info("[B2] Query embedding handled by LangChain retriever")
        
        # ======= B3: Retrieval (semantic search) =======
        logger.info(f"[B3] Retrieving context (top_k=10)...")
        context_chunks = []
        source_documents: List[Document] = []

        if document_id == 0:
            docs_query = db.query(Document).filter(Document.status == "ready")
            if current_user.role == UserRole.USER:
                docs_query = docs_query.filter(Document.is_public == True)
            elif current_user.role == UserRole.ADMIN:
                docs_query = docs_query.filter(
                    (Document.is_public == True) |
                    (Document.uploaded_by_id == current_user.id)
                )
            source_documents = docs_query.all()

            # Pull a small number of chunks per document to keep latency low
            for doc in source_documents:
                doc_chunks = chat_service.retrieve_context(
                    document_id=doc.id,
                    query=query,
                    top_k=3
                )
                for chunk in doc_chunks:
                    chunk["document_id"] = doc.id
                    chunk["document_title"] = doc.title or doc.original_filename
                context_chunks.extend(doc_chunks)

            context_chunks.sort(
                key=lambda c: (
                    -c.get("similarity_score", 0.0),
                    c.get("document_id", 0),
                    c.get("chunk_index", 0)
                )
            )
        else:
            context_chunks = chat_service.retrieve_context(
                document_id=document_id,
                query=query,
                top_k=10  # Hard limit
            )
            for chunk in context_chunks:
                chunk["document_id"] = document_id

        logger.info(f"[B3] Retrieved {len(context_chunks)} chunks")
        
        # ======= B4: Context assembly =======
        logger.info(f"[B4] Assembling context (max 4000 tokens)...")
        assembled_context = chat_service.assemble_context(
            context_chunks=context_chunks,
            max_tokens=4000  # Hard limit
        )
        logger.info(f"[B4] Context assembled: {assembled_context['token_count']} tokens")
        
        # ======= B5: Prompt ready =======
        prompt = chat_service.build_prompt(query, assembled_context)
        logger.info("[B5] Prompt prepared")

        # ======= B6: Streaming response =======
        logger.info("[B6] Starting LLM generation (streaming)...")
        start_gen_time = time.time()

        # Start SSE only after retrieval + prompt are ready
        event_id_counter += 1
        yield format_sse_event(
            "started",
            {"message": "Generation started", "timestamp": time.time()},
            event_id=str(event_id_counter)
        )
        
        full_response = ""
        
        # Stream tokens from LLM
        for token in await asyncio.to_thread(
            chat_service.generate_response_streaming,
            prompt
        ):
            full_response += token
            event_id_counter += 1
            
            # Send token event
            yield format_sse_event(
                "token",
                {"token": token, "timestamp": time.time()},
                event_id=str(event_id_counter)
            )
            
            # Periodic keepalive to prevent timeouts
            if event_id_counter % 20 == 0:
                yield format_sse_event(
                    "keepalive",
                    {"message": "still generating..."},
                    event_id=str(event_id_counter)
                )
        
        gen_time = time.time() - start_gen_time
        logger.info(f"[B5-B6] Generation complete in {gen_time:.2f}s | {len(full_response)} chars")
        
        # ======= B7: Store chat history =======
        logger.info(f"[B7] Storing chat history...")
        try:
            persist_doc_id = document_id
            if document_id == 0:
                persist_doc_id = context_chunks[0]["document_id"] if context_chunks else None

            if persist_doc_id is not None:
                chat_persistence.save_chat(
                    db=db,
                    user_id=current_user.id,
                    document_id=persist_doc_id,
                    question=query,
                    response=full_response,
                    relevance_score=context_chunks[0]["similarity_score"] if context_chunks else 0.0,
                    context_chunks=len(context_chunks)
                )
                logger.info(f"[B7] Chat history saved ✓")
        except Exception as e:
            logger.warning(f"[B7] Failed to save chat history: {e}")
        
        # Send "done" event with metadata and sources
        event_id_counter += 1
        yield format_sse_event(
            "done",
            {
                "message": "Generation complete",
                "sources": [
                    {
                        "chunk_id": c["chunk_id"],
                        "document_id": c.get("document_id"),
                        "document_title": c.get("document_title"),
                        "page": c.get("page_number"),
                        "similarity": c["similarity_score"],
                        "text_preview": c["text"][:100] + "..."
                    }
                    for c in context_chunks[:5]  # Top 5 sources
                ],
                "metadata": {
                    "generation_time": gen_time,
                    "context_chunks": len(context_chunks),
                    "tokens_used": len(full_response.split()),
                    "context_tokens": assembled_context["token_count"],
                    "top_similarity_score": context_chunks[0]["similarity_score"] if context_chunks else 0.0,
                    "model": settings.GEMINI_LLM_MODEL
                },
                "timestamp": time.time()
            },
            event_id=str(event_id_counter)
        )
        
        logger.info(f"✅ [B1-B7] Chat pipeline complete")
        
    except Exception as e:
        logger.error(f"❌ [Stream Error] {e}", exc_info=True)
        event_id_counter += 1
        yield format_sse_event(
            "error",
            {"error": str(e)},
            event_id=str(event_id_counter)
        )


# ======================================================================
# ENDPOINTS
# ======================================================================

@router.post("/stream")
async def chat_stream(
    request: ChatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    """
    SSE (Server-Sent Events) streaming chat endpoint.
    
    Real-time token streaming with:
    - Immediate first byte (< 500ms "started" event)
    - Line-by-line token events
    - Periodic keepalive to prevent timeouts
    - Final "done" event with sources and metadata
    
    Stream events:
    - "started": Generation began
    - "token": Single token from LLM
    - "keepalive": Periodic keepalive (prevents UI timeout)
    - "done": Generation complete with sources
    - "error": Error occurred
    """
    
    # Validate document exists and user has access
    if request.document_id != 0:
        document = db.query(Document).filter(Document.id == request.document_id).first()
        
        if not document:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Document not found"
            )
        
        # Check permissions
        if not document.is_public and current_user.role == UserRole.USER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to chat with this document"
            )
        
        if (document.is_public == False and 
            current_user.role == UserRole.ADMIN and 
            document.uploaded_by_id != current_user.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to chat with this document"
            )
        
        # Check if document is ready
        if document.status != "ready":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Document not ready for chat (status: {document.status})"
            )
    else:
        docs_query = db.query(Document).filter(Document.status == "ready")
        if current_user.role == UserRole.USER:
            docs_query = docs_query.filter(Document.is_public == True)
        elif current_user.role == UserRole.ADMIN:
            docs_query = docs_query.filter(
                (Document.is_public == True) |
                (Document.uploaded_by_id == current_user.id)
            )
        if docs_query.count() == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No documents available for chat"
            )
    
    # Input validation: question length + rate limiting checked by middleware
    if len(request.query) < 3 or len(request.query) > 1000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Question must be between 3 and 1000 characters"
        )
    
    # Stream response with SSE
    return StreamingResponse(
        stream_chat_response(request.document_id, request.query, current_user, db),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"  # Disable proxy buffering
        }
    )


@router.post("/message", response_model=ChatResponse)
async def chat_message(
    request: ChatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    """Non-streaming chat endpoint (for simple requests)"""
    
    # Validate document exists and user has access
    document = db.query(Document).filter(Document.id == request.document_id).first()
    
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found"
        )
    
    # Check permissions
    if not document.is_public and current_user.role == UserRole.USER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to chat with this document"
        )
    
    if (document.is_public == False and 
        current_user.role == UserRole.ADMIN and 
        document.uploaded_by_id != current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to chat with this document"
        )
    
    # Check if document is processed
    if not document.is_processed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Document must be processed before chatting"
        )
    
    logger.info(f"Chat message from {current_user.username} for document {document.id}")
    
    # Get chat response (non-streaming)
    chat_result = chat_service.get_chat_response(
        document_id=request.document_id,
        query=request.query,
        stream=False
    )
    
    return ChatResponse(
        success=True,
        message="Chat response generated",
        data={
            "document_id": request.document_id,
            "query": request.query,
            "response": chat_result["response"],
            "metadata": chat_result["metadata"]
        }
    )

@router.get("/documents")
async def get_chatable_documents(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    """Get list of documents that are ready for chatting (processed)"""
    
    query = db.query(Document).filter(Document.is_processed == True)
    
    # Non-admin users can only see public documents
    if current_user.role == UserRole.USER:
        query = query.filter(Document.is_public == True)
    
    # Admins can see public docs + their own private docs
    elif current_user.role == UserRole.ADMIN:
        query = query.filter(
            (Document.is_public == True) | 
            (Document.uploaded_by_id == current_user.id)
        )
    
    # Superadmins can see everything
    
    documents = query.offset(skip).limit(limit).all()
    
    # Format response
    result = []
    for doc in documents:
        page_count = db.query(func.max(DocumentChunk.page_number)).filter(
            DocumentChunk.document_id == doc.id
        ).scalar()
        state = db.query(IngestionState).filter(IngestionState.document_id == doc.id).first()
        ingestion = None
        if state:
            ingestion = {
                "status": state.status,
                "step": state.step,
                "error": state.error
            }
        file_size_kb = int(doc.file_size / 1024) if doc.file_size else 0
        result.append({
            "id": doc.id,
            "title": doc.title or doc.original_filename,
            "filename": doc.original_filename,
            "file_size_kb": file_size_kb,
            "pages": page_count,
            "is_public": doc.is_public,
            "status": doc.status,
            "is_processed": doc.is_processed,
            "processing_error": doc.processing_error,
            "ingestion": ingestion,
            "uploaded_by": doc.uploaded_by.username,
            "uploaded_at": doc.uploaded_at.isoformat() if doc.uploaded_at else None,
            "processed_at": doc.processed_at.isoformat() if doc.processed_at else None
        })
    
    return {
        "success": True,
        "message": f"Found {len(result)} chatable documents",
        "data": result
    }


@router.get("/history/{document_id}")
async def get_chat_history(
    document_id: int,
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    """Get persistent chat history for a document"""
    
    # Validate document access
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found"
        )
    
    # Check permissions
    if not document.is_public and current_user.role == UserRole.USER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to access this document"
        )
    
    if (document.is_public == False and 
        current_user.role == UserRole.ADMIN and 
        document.uploaded_by_id != current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to access this document"
        )
    
    # Get chat history
    history = chat_persistence.get_chat_history(
        db=db,
        user_id=current_user.id,
        document_id=document_id,
        limit=limit
    )
    
    return {
        "success": True,
        "message": f"Retrieved {len(history)} chat messages",
        "data": history
    }


@router.get("/history")
async def get_all_chat_history(
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    """Get all persistent chat history for current user"""
    
    history = chat_persistence.get_chat_history(
        db=db,
        user_id=current_user.id,
        limit=limit
    )
    
    # Get statistics
    stats = chat_persistence.get_chat_statistics(db=db, user_id=current_user.id)
    
    return {
        "success": True,
        "message": f"Retrieved {len(history)} chat messages",
        "statistics": stats,
        "data": history
    }


@router.delete("/history/{document_id}")
async def clear_chat_history(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user)
):
    """Clear chat history for a specific document"""
    
    # Validate document access
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found"
        )
    
    # Check permissions (only superadmin and document owner)
    if current_user.role not in [UserRole.SUPERADMIN, UserRole.ADMIN] or \
       (current_user.role == UserRole.ADMIN and document.uploaded_by_id != current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to clear this history"
        )
    
    # Clear history
    success = chat_persistence.clear_chat_history(
        db=db,
        user_id=current_user.id,
        document_id=document_id
    )
    
    return {
        "success": success,
        "message": "Chat history cleared successfully" if success else "Failed to clear history"
    }
