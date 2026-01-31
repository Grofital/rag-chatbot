import logging
from typing import List, Dict, Any, Generator

from app.services.llm_adapter import get_llm_adapter

logger = logging.getLogger(__name__)

# Simple in-memory query cache to avoid re-embedding common questions
_query_cache = {}

class ChatService:
    """
    Query Pipeline Implementation (B1-B7):
    - B2: Query embedding (in API)
    - B3: Retrieval with hard limits
    - B4: Context assembly with token budget
    - B5: Generate with streaming
    - B6: SSE streaming (in API)
    - B7: Persist (in API)
    """
    
    # Production safety limits (hard-coded, non-negotiable)
    MAX_TOP_K = 5
    MAX_CONTEXT_TOKENS = 1000
    MAX_ANSWER_TOKENS = 1000
    
    def __init__(self):
        self.relevance_threshold = 0.01  # Very low threshold - retrieve most content
        
    def retrieve_context(self, document_id: int, query: str, top_k: int = 10) -> List[Dict[str, Any]]:
        """
        B3: Retrieval (semantic search)
        
        - Enforce hard limit on top_k
        - Use full text from metadata (no DB queries)
        - Keep chunks in document order
        - Apply deduplication
        """
        try:
            # Enforce hard limit
            top_k = min(top_k, self.MAX_TOP_K)
            
            from app.services.langchain_rag import retrieve_context

            context_chunks = retrieve_context(
                document_id=document_id,
                query=query,
                top_k=top_k,
                threshold=0.01
            )

            logger.info(f"[B3] Retrieved {len(context_chunks)} chunks (LangChain) | Query: {query[:50]}...")
            return context_chunks
            
        except Exception as e:
            logger.error(f"[B3] Error retrieving context: {e}", exc_info=True)
            return []
    
    def estimate_tokens(self, text: str) -> int:
        """Simple token count estimate (4 chars ~ 1 token for English)"""
        return max(1, len(text) // 4)
    
    def assemble_context(self, context_chunks: List[Dict[str, Any]], max_tokens: int = 4000) -> Dict[str, Any]:
        """
        B4: Context assembly (the "RAG prompt")
        
        - Remove duplicate chunks (done in retrieval)
        - Keep chunks in doc order (done in retrieval)
        - Enforce strict context token budget
        - Format with citations
        """
        
        # Enforce hard limit
        max_tokens = min(max_tokens, self.MAX_CONTEXT_TOKENS)
        
        assembled_text = ""
        total_tokens = 0
        chunks_used = []
        
        for chunk in context_chunks:
            chunk_text = chunk["text"]
            chunk_tokens = self.estimate_tokens(chunk_text)
            
            # Stop if we'd exceed token budget
            if total_tokens + chunk_tokens > max_tokens:
                logger.info(f"[B4] Reached context token budget ({total_tokens} tokens)")
                break
            
            # Add chunk with citation format: [doc: ABC | page: 12 | chunk: 5]
            page_info = f" | page: {chunk['page_number']}" if chunk.get("page_number") else ""
            doc_title = chunk.get("document_title")
            doc_info = f" | doc: {doc_title}" if doc_title else ""
            if not doc_info and chunk.get("document_id") is not None:
                doc_info = f" | doc_id: {chunk['document_id']}"
            citation = f"[chunk: {chunk['chunk_index']}{page_info}{doc_info}]"
            
            assembled_text += f"{citation}\n{chunk_text}\n\n"
            total_tokens += chunk_tokens
            chunks_used.append(chunk)
        
        logger.info(f"[B4] Context assembled: {len(chunks_used)} chunks, {total_tokens} tokens")
        
        return {
            "text": assembled_text,
            "token_count": total_tokens,
            "chunks_used": chunks_used
        }
    
    def format_rag_prompt(self, query: str, context: Dict[str, Any]) -> str:
        """
        Format the RAG prompt for LLM.
        
        This is where we enforce:
        - System instructions
        - Token budget
        - Citation requirements
        """
        
        context_text = context.get("text", "")
        
        if not context_text.strip():
            return f"""You are a helpful assistant. The document appears to be empty or no relevant context was found.

Question: {query}

Please inform the user that no relevant information was found in the document.

Answer:"""
        
        # Optimized prompt for Mistral
        prompt = f"""You are a helpful assistant that answers questions in detail ONLY using the provided document context. You need to learn from the document and provide accurate, factual answers based solely on its content.
        Also make sure to be smart emough to answer all questions in detail and if there is any references to the previous text in the document.

CRITICAL RULES:
1. Use ONLY the information provided in the document below
2. If the answer is not in the document, say "I cannot find this information in the document"
3. Always cite which chunk you used: [chunk: X]
4. Be concise and factual
5. Do not make up information
6. give me the answers in bullet points if there are multiple answers

---
DOCUMENT CONTEXT:
{context_text}
---

QUESTION: {query}

ANSWER:"""
        
        return prompt

    def build_prompt(self, query: str, context: Dict[str, Any]) -> str:
        return self.format_rag_prompt(query, context)
    
    def generate_response_streaming(self, prompt: str) -> Generator[str, None, None]:
        """
        B5: Generate answer (LLM with streaming)
        
        - Call LLM adapter with streaming enabled
        - Low temperature (0.1-0.4) for factual answers
        - Hard limit on max tokens
        """
        try:
            logger.info("[B5] LLM streaming starting")

            full_response = ""
            token_count = 0

            adapter = get_llm_adapter()
            for token in adapter.generate(prompt, max_tokens=self.MAX_ANSWER_TOKENS):
                if token:
                    full_response += token
                    token_count += 1
                    yield token
                    
                    # Log every 50 tokens
                    if token_count % 50 == 0:
                        logger.debug(f"[B5] Generated {token_count} tokens so far...")
            
            logger.info(f"[B5] Generation complete | {token_count} tokens, {len(full_response)} chars")

        except Exception as e:
            logger.error(f"[B5] Error generating response: {e}", exc_info=True)
            yield f" [Error generating response: {str(e)}]"
    
    def get_chat_response(self, document_id: int, query: str, stream: bool = True) -> Dict[str, Any]:
        """
        Legacy method for non-streaming responses (kept for compatibility).
        The new streaming endpoint uses generate_response_streaming directly.
        """
        
        # Retrieve context
        context_chunks = self.retrieve_context(document_id, query)
        
        # Assemble context with token budget
        context = self.assemble_context(context_chunks)
        
        # Prepare response metadata
        metadata = {
            "document_id": document_id,
            "query": query,
            "context_chunks_retrieved": len(context_chunks),
            "top_similarity_score": max([c["similarity_score"] for c in context_chunks]) if context_chunks else 0,
            "context_tokens": context["token_count"]
        }
        
        if stream:
            return {
                "metadata": metadata,
                "stream_generator": self.generate_response_streaming(
                    self.build_prompt(query, context)
                )
            }
        else:
            # For non-streaming, collect all generated text
            response_text = ""
            for token in self.generate_response_streaming(self.build_prompt(query, context)):
                response_text += token
            
            return {
                "metadata": metadata,
                "response": response_text.strip()
            }

# Global instance
chat_service = ChatService()
