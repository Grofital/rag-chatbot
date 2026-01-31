import streamlit as st

def render_users_page():
    """Render the user management page (superadmin only)"""

    st.markdown(
        """
        <style>
        div.stButton > button {
            padding: 0.35rem 0.75rem;
            min-height: 2.2rem;
        }
        hr {
            margin: 0.75rem 0;
        }
        </style>
        """,
        unsafe_allow_html=True
    )
    
    # Check authentication
    if not st.session_state.get("authenticated", False):
        st.warning("Please log in to access user management.")
        return
    
    user = st.session_state.get("current_user", {})
    role = user.get('role', 'user').lower()
    
    # Only superadmin can manage users
    if role != "superadmin":
        st.error("You need superadmin privileges to manage users.")
        return
    
    st.markdown("## User Management")
    
    # Get API client
    api_client = st.session_state.get("api_client")
    if not api_client:
        st.error("API client not initialized. Please refresh the page.")
        return
    
    # Tabs for different functions
    tab1, tab2 = st.tabs(["User List", "Create User"])
    
    with tab1:
        st.markdown("### Existing Users")
        
        # Fetch users
        with st.spinner("Loading users..."):
            users = api_client.get_users()
        
        if not users:
            st.info("No users found.")
        else:
            # Display users in a table
            for user_data in users:
                with st.container():
                    col1, col2, col3, col4 = st.columns([2.2, 0.8, 1.0, 1.0], gap="small")
                    
                    with col1:
                        # User info
                        st.markdown(f"**{user_data.get('username', 'Unknown')}**")
                        st.caption(f"{user_data.get('email', 'No email')}")
                        st.caption(f"{user_data.get('role', 'user').title()} | {'Active' if user_data.get('is_active') else 'Inactive'}")
                    
                    with col2:
                        # Edit button (disabled for now)
                        st.button("Edit", key=f"edit_user_{user_data['id']}", 
                                 disabled=True, use_container_width=True)
                    
                    with col3:
                        # Toggle active status
                        current_status = "Deactivate" if user_data.get('is_active') else "Activate"
                        if st.button(current_status, key=f"toggle_{user_data['id']}", use_container_width=True):
                            # Toggle user status
                            result = api_client.toggle_user_active(user_data['id'])
                            if result and result.get("success"):
                                action = "deactivated" if current_status == "Deactivate" else "activated"
                                st.success(f"User {action}.")
                                st.rerun()
                    
                    with col4:
                        # Delete button (only for non-superadmin users)
                        if user_data.get('role') != "superadmin" and user_data.get('id') != st.session_state.current_user.get('user_id'):
                            confirm_key = f"confirm_delete_user_{user_data['id']}"
                            if st.button("Delete", key=f"delete_{user_data['id']}",
                                        type="secondary", use_container_width=True):
                                if st.session_state.get(confirm_key, False):
                                    result = api_client.delete_user(user_data['id'])
                                    if result and result.get("success"):
                                        st.success("User deleted successfully.")
                                        st.session_state[confirm_key] = False
                                        st.rerun()
                                    else:
                                        detail = result.get("detail") if isinstance(result, dict) else None
                                        st.error(detail or "Failed to delete user.")
                                else:
                                    st.warning(f"Click again to confirm delete for {user_data.get('username')}.")
                                    st.session_state[confirm_key] = True
                    st.markdown("---")
    
    with tab2:
        st.markdown("### Create New User")
        
        with st.form("create_user_form"):
            col1, col2 = st.columns(2, gap="small")
            
            with col1:
                email = st.text_input("Email", placeholder="user@example.com")
                username = st.text_input("Username", placeholder="username")
                full_name = st.text_input("Full Name", placeholder="Optional")
            
            with col2:
                password = st.text_input("Password", type="password")
                confirm_password = st.text_input("Confirm Password", type="password")
                
                role_options = ["user", "admin", "superadmin"]
                role = st.selectbox("Role", role_options)
            
            # Validation
            if password != confirm_password:
                st.error("Passwords do not match!")
            
            submit = st.form_submit_button("Create User", type="primary", use_container_width=True)
            
            if submit:
                if not all([email, username, password]):
                    st.error("Please fill in all required fields.")
                elif "@" not in email or "." not in email:
                    st.error("Please enter a valid email address.")
                elif len(username) < 3:
                    st.error("Username must be at least 3 characters.")
                elif len(password) < 6:
                    st.error("Password must be at least 6 characters.")
                elif password != confirm_password:
                    st.error("Passwords do not match!")
                else:
                    with st.spinner("Creating user..."):
                        result = api_client.create_user(
                            username=username,
                            email=email,
                            password=password,
                            full_name=full_name if full_name else "",
                            role=role
                        )
                    
                    if not result:
                        st.error("Failed to create user.")
                    elif result.get("error"):
                        detail = result.get("detail", "User creation failed.")
                        if isinstance(detail, list):
                            for item in detail:
                                msg = item.get("msg", str(item))
                                st.error(msg)
                        else:
                            st.error(detail)
                    else:
                        st.success(f"User {username} created successfully.")
                        st.rerun()
