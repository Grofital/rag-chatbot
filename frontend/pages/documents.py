import streamlit as st

def render_documents_page():
    """Render the documents management page"""
    
    # Check authentication
    if not st.session_state.get("authenticated", False):
        st.warning("Please log in to access documents.")
        return
    
    user = st.session_state.get("current_user", {})
    role = user.get('role', 'user').lower()
    user_id = user.get('user_id')
    
    st.markdown("## All Documents")
    
    # Get API client
    api_client = st.session_state.get("api_client")
    if not api_client:
        st.error("API client not initialized. Please refresh the page.")
        return
    
    # Fetch all documents
    with st.spinner("Loading documents..."):
        documents_response = api_client.get_documents()
    
    # Handle response format
    if isinstance(documents_response, dict) and "data" in documents_response:
        documents = documents_response["data"]
    elif isinstance(documents_response, list):
        documents = documents_response
    else:
        documents = []
    
    if not documents:
        st.info("No documents found.")
        return
    
    # Display documents in a table
    st.markdown(f"### Found {len(documents)} documents")
    
    for doc in documents:
        # Skip if doc is not a dictionary
        if not isinstance(doc, dict):
            continue
            
        with st.container():
            # Determine available actions for this document
            is_owner = doc.get('uploaded_by_id') == user_id
            can_retry = (role == "superadmin") or (role == "admin" and is_owner)
            can_delete = (role == "superadmin") or (role == "admin" and is_owner)

            if can_retry and can_delete:
                col_info, col_retry, col_delete = st.columns([3, 1, 1], gap="small")
            elif can_retry or can_delete:
                col_info, col_action = st.columns([3, 1], gap="small")
            else:
                col_info = st.container()

            with col_info:
                # Document info
                visibility = "Public" if doc.get('is_public') else "Private"
                status = "Ready" if doc.get('embeddings_created_at') else ("Processed" if doc.get('is_processed') else "Uploaded")
                
                st.markdown(f"**{doc.get('title', 'Untitled')}**")
                st.caption(f"File: {doc.get('original_filename', 'Unknown')} | {visibility} | {status}")
                st.caption(f"Uploaded by: {doc.get('uploaded_by_username', 'Unknown')}")

            doc_id = doc.get('id')

            if can_retry and doc_id:
                target_col = col_retry if (can_retry and can_delete) else col_action
                with target_col:
                    if st.button("Retry Ingestion", key=f"retry_{doc_id}", use_container_width=True):
                        with st.spinner("Retrying ingestion..."):
                            result = api_client.retry_ingestion(doc_id)
                            if result and result.get('success'):
                                st.success("Ingestion retry started")
                                st.rerun()
                            else:
                                st.error("Failed to retry ingestion")

            if can_delete and doc_id:
                target_col = col_delete if (can_retry and can_delete) else col_action
                with target_col:
                    if st.button("Delete", key=f"delete_{doc_id}", type="secondary", use_container_width=True):
                        # Confirmation dialog
                        if st.session_state.get(f"confirm_delete_{doc_id}", False):
                            result = api_client.make_request("DELETE", f"/api/v1/documents/{doc_id}")
                            if result and result.get('success'):
                                st.success("Document deleted.")
                                st.session_state[f"confirm_delete_{doc_id}"] = False
                                st.rerun()
                            else:
                                st.error("Failed to delete document.")
                        else:
                            st.warning("Click again to confirm deletion")
                            st.session_state[f"confirm_delete_{doc_id}"] = True
            
            st.markdown("---")
    
    # Document actions based on role
    if role in ["superadmin", "admin"]:
        st.markdown("### Document Actions")
        
        col1, col2 = st.columns(2, gap="small")
        
        with col1:
            if st.button("Upload New Document", use_container_width=True):
                st.session_state.page = "upload"
                st.rerun()
        
        with col2:
            if st.button("Refresh List", use_container_width=True):
                st.rerun()
    else:
        if st.button("Refresh List", use_container_width=True):
            st.rerun()
