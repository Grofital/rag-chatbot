import streamlit as st
import json
import time
import logging
import requests
from typing import Dict, Any, Optional

logger = logging.getLogger(__name__)


def parse_sse_stream(response) -> Optional[Dict[str, Any]]:
    """
    Parse Server-Sent Events (SSE) stream from the backend.

    Events:
    - "started": Generation began (triggers spinner end, response start)
    - "token": Single token from LLM (buffer and display)
    - "keepalive": Periodic keepalive (silently skip)
    - "done": Generation complete (show sources/metadata)
    - "error": Error occurred
    """

    full_response = ""
    sources = []
    metadata = {}
    response_placeholder = st.empty()
    sources_placeholder = st.empty()

    current_event_type = None

    try:
        for line in response.iter_lines(decode_unicode=True):
            if not line:
                continue

            if isinstance(line, bytes):
                try:
                    line = line.decode("utf-8", errors="replace")
                except Exception:
                    continue

            if line.startswith("event: "):
                current_event_type = line[7:].strip()
                continue

            if not line.startswith("data: "):
                continue

            if not current_event_type:
                continue

            raw_data = line[6:]
            try:
                event_data = json.loads(raw_data)
            except Exception:
                event_data = {"raw": raw_data}

            event_type = current_event_type

            if event_type == "started":
                logger.info("[SSE] Received 'started' event")
                # Spinner will automatically end when we use st.empty()

            elif event_type == "token":
                token = event_data.get("token", "")
                if token:
                    full_response += token
                    with response_placeholder.container():
                        st.markdown(full_response)

            elif event_type == "keepalive":
                # Silently skip keepalive events
                logger.debug("[SSE] Received keepalive")
                pass

            elif event_type == "done":
                with response_placeholder.container():
                    st.markdown(full_response)

                # Display sources and metadata
                sources = event_data.get("sources", [])
                metadata = event_data.get("metadata", {})

                logger.info(f"[SSE] Generation complete: {len(full_response)} chars")

                # Show sources if available
                if sources:
                    with sources_placeholder.expander("Sources Used"):
                        for i, source in enumerate(sources, 1):
                            page_info = f" (Page {source['page']})" if source.get('page') else ""
                            similarity = source.get('similarity', 0)
                            st.markdown(f"""
**Source {i}{page_info}**
Relevance: {similarity:.1%}
```
{source['text_preview']}
```
""")

                # Show generation metadata
                if metadata:
                    with st.expander("Generation Details"):
                        col1, col2, col3 = st.columns(3)
                        with col1:
                            st.metric("Generation Time", f"{metadata.get('generation_time', 0):.1f}s")
                        with col2:
                            st.metric("Context Chunks", metadata.get('context_chunks', 0))
                        with col3:
                            st.metric("Tokens", metadata.get('tokens_used', 0))
                return {
                    "response": full_response,
                    "metadata": metadata,
                    "sources": sources
                }

            elif event_type == "error":
                error_msg = event_data.get("error", "Unknown error")
                logger.error(f"[SSE] Error: {error_msg}")
                with response_placeholder.container():
                    st.error(f"Generation failed: {error_msg}")
                return None

        # Final display
        if full_response:
            with response_placeholder.container():
                st.markdown(full_response)
            return {
                "response": full_response,
                "metadata": metadata,
                "sources": sources
            }

    except Exception as e:
        logger.error(f"[SSE] Stream parsing error: {e}", exc_info=True)
        st.error(f"Stream parsing failed: {str(e)}")
        return None

def render_chat_page():
    """Render the complete professional chat interface with SSE streaming"""
    
    # Check authentication
    if not st.session_state.get("authenticated", False):
        st.warning("Please log in to access the chat.")
        return
    
    user = st.session_state.get("current_user", {})
    role = user.get('role', 'user').lower()
    
    # Professional page header
    st.set_page_config(page_title="Chat with Documents", layout="wide")

    # Fixed bottom chat input styling
    st.markdown(
        """
        <style>
        .main .block-container {
            padding-bottom: 7rem;
        }
        [data-testid="stChatInput"] {
            position: fixed;
            bottom: 0.75rem;
            left: 50%;
            transform: translateX(-50%);
            width: min(1100px, calc(100% - 2rem));
            max-width: 1100px;
            z-index: 1000;
            background: white;
            padding: 0.5rem 0.75rem;
            border-radius: 0.75rem;
            box-shadow: 0 6px 24px rgba(0,0,0,0.08);
        }
        @media (max-width: 900px) {
            [data-testid="stChatInput"] {
                left: 50%;
                width: calc(100% - 1.5rem);
            }
        }
        </style>
        """,
        unsafe_allow_html=True
    )
    
    col1, col2 = st.columns([1, 4])
    with col1:
        st.markdown("## ")
    with col2:
        st.markdown("# Chat with Documents")
    
    st.divider()
    
    # Get API client
    api_client = st.session_state.get("api_client")
    if not api_client:
        st.error("API client not initialized. Please refresh the page.")
        return
    
    # Refresh button (admins only)
    if role != "user":
        if st.button("🔄 Refresh Documents", key="refresh_docs"):
            st.rerun()

    # Fetch chatable documents (processed only)
    with st.spinner("Loading available documents..."):
        response = api_client.get_chatable_documents()
        documents = response if isinstance(response, list) else response.get('data', []) if isinstance(response, dict) else []
    
    if not documents:
        if role in ["admin", "superadmin"]:
            st.info("""
            **No documents available yet.**
            
            To get started:
            1. Go to the Upload section
            2. Upload a PDF document
            3. Wait for processing to complete
            4. Return here to chat
            """)
            
            if st.button("📤 Upload Documents", type="primary", use_container_width=True):
                st.session_state.page = "upload"
                st.rerun()
        else:
            st.info("No documents available for chatting. Please ask an admin to upload documents.")
        return
    
    # Create two-column layout: document selector + chat
    col_left, col_right = st.columns([1.2, 3], gap="large")
    
    # LEFT COLUMN: Document Selection
    with col_left:
        if role != "user":
            st.markdown("###  Available Documents")
        else:
            st.empty()

        # Filter and sort documents
        available_docs = sorted(documents, key=lambda x: x.get('title', '').lower())

        selected_opt = None
        selected_doc = None
        selected_doc_id = None

        if role == "user":
            selected_doc_id = 0
        else:
            # Create document selector
            doc_options = []
            for doc in available_docs:
                icon = "??" if doc.get('is_public', True) else "??"
                # Check document processing status
                status_map = {
                    "ready": "?",
                    "processing": "?",
                    "pending": "?",
                    "failed": "?"
                }
                status = status_map.get(doc.get('status', 'pending'), "?")
                doc_options.append({
                    "label": f"{icon} {doc['title']} {status}",
                    "value": doc['id'],
                    "doc": doc
                })

            # Document selection
            selected_option = st.selectbox(
                "Select document:",
                options=[opt["label"] for opt in doc_options],
                key="doc_selector",
                label_visibility="collapsed"
            )

            # Get selected document
            selected_opt = next((opt for opt in doc_options if opt["label"] == selected_option), None)

            if selected_opt:
                selected_doc = selected_opt["doc"]
                selected_doc_id = selected_opt["value"]

                # Show document info
                st.divider()
                st.markdown("**?? Document Info**")

                col_info1, col_info2 = st.columns(2)
                with col_info1:
                    st.metric("Pages", selected_doc.get('pages', 'N/A'))
                with col_info2:
                    st.metric("Size", f"{selected_doc.get('file_size_kb', 0)/1024:.1f}MB" if selected_doc.get('file_size_kb', 0) > 1024 else f"{selected_doc.get('file_size_kb', 0)}KB")

                # Show access info
                access_type = "?? Public" if selected_doc.get('is_public', True) else "?? Private"
                st.caption(f"**Access:** {access_type}")

                # Show processing status with details
                doc_status = selected_doc.get('status', 'pending')
                status_messages = {
                    "ready": "? Ready for chat",
                    "processing": "? Processing (may take a minute)...",
                    "pending": "? Waiting to process...",
                    "failed": "? Processing failed"
                }

                if doc_status == "ready":
                    st.success(status_messages.get(doc_status, "Status unknown"))
                elif doc_status == "failed":
                    st.error(status_messages.get(doc_status, "Status unknown"))
                    error_msg = selected_doc.get('processing_error')
                    if error_msg:
                        st.caption(f"Error: {error_msg}")
                else:
                    st.warning(status_messages.get(doc_status, "Status unknown"))
    # RIGHT COLUMN: Chat Interface
    with col_right:
        if role != "user":
            if selected_opt is None:
                st.info("Select a document from the left to start chatting.")
                return
            
            doc_status = selected_doc.get('status', 'pending')
            if doc_status != 'ready':
                st.warning(f"? Document is not ready for chat yet (status: {doc_status}). Please try again in a moment.")
                return
        else:
            if not available_docs:
                st.info("No documents available for chat.")
                return

        # Initialize chat history in session state
        chat_key = f"chat_history_{selected_doc_id}"
        if chat_key not in st.session_state:
            st.session_state[chat_key] = []
        
        chat_history = st.session_state[chat_key]
        
        # Display chat history
        for message in chat_history:
            role_name = "user" if message["role"] == "user" else "assistant"
            avatar = "👤" if role_name == "user" else "🤖"
            
            with st.chat_message(role_name, avatar=avatar):
                st.markdown(message["content"])
                
                # Show metadata for AI responses
                if message["role"] == "assistant" and message.get("metadata"):
                    with st.expander("📊 Response Details"):
                        metadata = message["metadata"]
                        col1, col2, col3 = st.columns(3)
                        with col1:
                            score = metadata.get('top_similarity_score', 0)
                            st.metric("Relevance", f"{score:.1%}")
                        with col2:
                            chunks = metadata.get('context_chunks_retrieved', 0)
                            st.metric("Sources", chunks)
                        with col3:
                            st.write(f"**Tokens:** {metadata.get('context_tokens', 0)}")
                
                st.caption(f"*{message.get('timestamp', '')}*")
        
        # Chat input
        st.divider()
        question = st.chat_input("Ask a question about the document...", key=f"chat_input_{selected_doc_id}")
        
        if question:
            # Validate question length
            if len(question) < 3:
                st.error("Question too short. Please ask something more specific.")
                return
            if len(question) > 1000:
                st.error("Question too long. Please keep it under 1000 characters.")
                return
            
            # Add user message to history immediately
            user_message = {
                "role": "user",
                "content": question,
                "timestamp": time.strftime("%H:%M:%S")
            }
            st.session_state[chat_key].append(user_message)
            
            # Display user message
            with st.chat_message("user", avatar="👤"):
                st.markdown(question)
                st.caption(f"*{user_message['timestamp']}*")
            
            # Get AI response with SSE streaming
            with st.spinner("Generating response..."):
                try:
                    # Make streaming request with stream=True
                    headers = api_client.headers.copy()
                    response = requests.post(
                        f"{api_client.base_url}/api/v1/chat/stream",
                        json={"document_id": selected_doc_id, "query": question},
                        headers=headers,
                        stream=True,
                        timeout=600  # 10 minutes for model generation
                    )
                    
                    response.raise_for_status()
                    
                    # Parse SSE stream and display
                    st.write("---")  # Visual separator
                    with st.chat_message("assistant", avatar="🤖"):
                        stream_result = parse_sse_stream(response)

                        if stream_result and stream_result.get("response"):
                            # Add AI message to history
                            metadata = stream_result.get("metadata", {})
                            sources = stream_result.get("sources", [])
                            history_metadata = {
                                "streaming": "SSE",
                                "top_similarity_score": metadata.get("top_similarity_score", 0),
                                "context_chunks_retrieved": metadata.get("context_chunks", len(sources)),
                                "context_tokens": metadata.get("context_tokens", 0),
                                "tokens_used": metadata.get("tokens_used", 0)
                            }
                            ai_message = {
                                "role": "assistant",
                                "content": stream_result.get("response"),
                                "timestamp": time.strftime("%H:%M:%S"),
                                "metadata": history_metadata
                            }
                            st.session_state[chat_key].append(ai_message)
                            st.caption(f"*{ai_message['timestamp']}*")
                
                except requests.exceptions.Timeout:
                    st.error("⏱️ Request timed out. The model is taking too long. Try a simpler question or wait a bit.")
                except requests.exceptions.HTTPError as e:
                    error_detail = e.response.json().get("detail", str(e)) if e.response else str(e)
                    st.error(f"❌ {error_detail}")
                except requests.exceptions.RequestException as e:
                    st.error(f"❌ Connection error: {str(e)}")
                except Exception as e:
                    logger.error(f"Chat error: {e}", exc_info=True)
                    st.error(f"❌ Error: {str(e)}")
        
        # Controls
        st.divider()
        col1, col2, col3 = st.columns(3)
        
        with col1:
            if st.button("🗑️ Clear Chat", use_container_width=True):
                st.session_state[chat_key] = []
                st.rerun()
        
        with col2:
            if st.button("💾 Export Chat", use_container_width=True):
                if chat_history:
                    export_text = f"Chat: {selected_doc.get('title', 'Document')}\n"
                    export_text += f"Date: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                    export_text += "=" * 60 + "\n\n"
                    
                    for message in chat_history:
                        role = "👤 User" if message["role"] == "user" else "🤖 AI"
                        export_text += f"{role} ({message.get('timestamp', '')}):\n"
                        export_text += f"{message['content']}\n\n"
                    
                    st.download_button(
                        label="Download",
                        data=export_text,
                        file_name=f"chat_{selected_doc_id}_{time.strftime('%Y%m%d_%H%M%S')}.txt",
                        mime="text/plain",
                        use_container_width=True
                    )
                else:
                    st.warning("No chat history to export")
        
        with col3:
            if st.button("💡 Tips", use_container_width=True):
                with st.expander("How to Get Better Answers"):
                    st.markdown("""
                    **✅ Best Practices:**
                    - Ask specific, focused questions
                    - Reference page numbers when available
                    - Use keywords from the document
                    - Ask one question at a time
                    
                    **❌ Avoid:**
                    - Questions unrelated to the document
                    - Vague or unclear phrasing
                    - Multiple questions at once
                    - Expecting external knowledge
                    
                    **⏱️ Timing:**
                    - First byte: < 1 second (tokens start streaming)
                    - Full response: 30-60 seconds
                    - Sources shown after generation completes
                    """)
