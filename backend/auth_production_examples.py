#!/usr/bin/env python
"""
Production-ready improvements for admin authentication and account security.
Add these to your backend gradually.
"""

# ============================================================================
# 1. ENHANCED USER MODEL WITH SECURITY FIELDS
# ============================================================================

from sqlalchemy import Column, Integer, String, Boolean, DateTime, Enum
from sqlalchemy.sql import func
import enum
from app.database import Base
from datetime import datetime, timedelta

class UserRole(str, enum.Enum):
    USER = "user"
    ADMIN = "admin"
    SUPERADMIN = "superadmin"

class User(Base):
    """Enhanced user model with security features"""
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    username = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    full_name = Column(String, nullable=True)
    role = Column(Enum(UserRole), default=UserRole.USER, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    
    # Security fields
    failed_login_attempts = Column(Integer, default=0)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    password_changed_at = Column(DateTime(timezone=True), server_default=func.now())
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    requires_password_change = Column(Boolean, default=False)  # Force change on first login
    
    # Metadata
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    
    def __repr__(self):
        return f"<User(id={self.id}, email={self.email}, role={self.role})>"


# ============================================================================
# 2. ENHANCED LOGIN ENDPOINT WITH SECURITY
# ============================================================================

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from datetime import timedelta, datetime
from app.database import get_db
from app.models.user import User, UserRole
from app.schemas.auth import Token, LoginRequest
from app.auth.utils import verify_password, create_access_token, get_password_hash
from app.utils import create_response, get_logger

router = APIRouter(prefix="/auth", tags=["authentication"])
logger = get_logger(__name__)

# Configuration
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_DURATION_MINUTES = 15
PASSWORD_CHANGE_DAYS = 90

@router.post("/login", response_model=Token)
async def login(
    credentials: LoginRequest,
    db: Session = Depends(get_db)
):
    """
    Secure login endpoint with:
    - Account lockout after failed attempts
    - Password expiry tracking
    - Login audit logging
    - User activity tracking
    """
    
    # Find user by username OR email
    user = db.query(User).filter(
        (User.username == credentials.username) | (User.email == credentials.username)
    ).first()
    
    if not user:
        logger.warning(f"Login attempt with non-existent user: {credentials.username}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # Check if account is locked
    if user.locked_until and user.locked_until > datetime.utcnow():
        lockout_remaining = (user.locked_until - datetime.utcnow()).seconds // 60
        logger.warning(f"Login attempt on locked account: {user.username} (locked {lockout_remaining}m)")
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Account locked due to too many failed attempts. Try again in {lockout_remaining} minutes."
        )
    
    # Check if user is active
    if not user.is_active:
        logger.warning(f"Login attempt on inactive user: {user.username}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated"
        )
    
    # Verify password
    if not verify_password(credentials.password, user.hashed_password):
        # Increment failed attempts
        user.failed_login_attempts += 1
        
        # Lock account if max attempts exceeded
        if user.failed_login_attempts >= MAX_LOGIN_ATTEMPTS:
            user.locked_until = datetime.utcnow() + timedelta(minutes=LOCKOUT_DURATION_MINUTES)
            logger.warning(f"Account locked: {user.username} (after {user.failed_login_attempts} attempts)")
        
        db.commit()
        logger.warning(f"Failed password attempt for user: {user.username} (attempt {user.failed_login_attempts})")
        
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # Check if password requires change
    if user.requires_password_change:
        logger.info(f"User login successful but password change required: {user.username}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password change required. Please update your password."
        )
    
    # Check if password is expired
    password_age_days = (datetime.utcnow() - user.password_changed_at).days if user.password_changed_at else 999
    if password_age_days > PASSWORD_CHANGE_DAYS and user.role != UserRole.SUPERADMIN:
        # For regular users, require password change
        # For superadmin, allow but warn
        logger.warning(f"Password expired for user: {user.username} ({password_age_days} days old)")
        if user.role == UserRole.USER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Password has expired. Please change your password."
            )
    
    # Reset failed attempts on successful login
    user.failed_login_attempts = 0
    user.locked_until = None
    user.last_login_at = datetime.utcnow()
    db.commit()
    
    # Create JWT token
    access_token_expires = timedelta(hours=24)
    access_token = create_access_token(
        data={
            "user_id": user.id,
            "role": user.role.value,
            "sub": user.username
        },
        expires_delta=access_token_expires
    )
    
    logger.info(f"User logged in successfully: {user.username} (role: {user.role})")
    
    response_data = Token(
        access_token=access_token,
        token_type="bearer",
        user_id=user.id,
        role=user.role.value
    )
    
    # If password is old but not expired, add warning flag
    if password_age_days > (PASSWORD_CHANGE_DAYS - 14):
        response_data.password_expiring_soon = True
    
    return response_data


@router.post("/change-password")
async def change_password(
    old_password: str,
    new_password: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Allow users to change their password"""
    
    if not verify_password(old_password, current_user.hashed_password):
        logger.warning(f"Password change attempt with wrong password: {current_user.username}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect"
        )
    
    # Update password
    current_user.hashed_password = get_password_hash(new_password)
    current_user.password_changed_at = datetime.utcnow()
    current_user.requires_password_change = False
    db.commit()
    
    logger.info(f"Password changed for user: {current_user.username}")
    return create_response(success=True, message="Password changed successfully")


# ============================================================================
# 3. ENHANCED INIT_DB WITH ENV VAR SUPPORT
# ============================================================================

import os
import sys
from app.database import engine, Base, SessionLocal
from app.models.user import User, UserRole
from app.auth.utils import get_password_hash

def init_db_with_env():
    """
    Initialize database with environment variable support.
    
    Environment variables:
    - SUPERADMIN_USERNAME (default: 'superadmin')
    - SUPERADMIN_EMAIL (default: 'superadmin@artikle.local')
    - SUPERADMIN_PASSWORD (default: 'superadmin123')
    
    Production: Set these in .env.local or deployment config
    """
    
    print("🔄 Creating database tables...")
    Base.metadata.create_all(bind=engine)
    print("✅ Database tables created successfully!")
    
    db = SessionLocal()
    
    try:
        # Get credentials from environment or use defaults
        superadmin_username = os.getenv("SUPERADMIN_USERNAME", "superadmin")
        superadmin_email = os.getenv("SUPERADMIN_EMAIL", "superadmin@artikle.local")
        superadmin_password = os.getenv("SUPERADMIN_PASSWORD", "superadmin123")
        
        # Check if superadmin already exists
        existing_superadmin = db.query(User).filter(
            User.username == superadmin_username
        ).first()
        
        if existing_superadmin:
            print(f"⚠️  Superadmin user already exists: {superadmin_username}")
            print(f"   Email: {existing_superadmin.email}")
        else:
            superadmin = User(
                email=superadmin_email,
                username=superadmin_username,
                hashed_password=get_password_hash(superadmin_password),
                full_name="Super Administrator",
                role=UserRole.SUPERADMIN,
                is_active=True,
                password_changed_at=datetime.utcnow()
            )
            db.add(superadmin)
            db.commit()
            print(f"✅ Superadmin created successfully!")
            print(f"   Username: {superadmin_username}")
            print(f"   Email: {superadmin_email}")
            print(f"   Role: SUPERADMIN")
            print(f"\n⚠️  IMPORTANT: Change password on first login!")
    
    finally:
        db.close()

if __name__ == "__main__":
    init_db_with_env()


# ============================================================================
# 4. PASSWORD VALIDATION SCHEMA
# ============================================================================

from pydantic import BaseModel, Field, field_validator
import re

class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    email: str = Field(...)
    password: str = Field(..., min_length=12)
    full_name: str = Field(..., min_length=1)
    role: UserRole = Field(default=UserRole.USER)
    
    @field_validator('email')
    @classmethod
    def validate_email(cls, v):
        if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', v):
            raise ValueError('Invalid email address')
        return v
    
    @field_validator('username')
    @classmethod
    def validate_username(cls, v):
        if not re.match(r'^[a-zA-Z0-9_-]+$', v):
            raise ValueError('Username can only contain letters, numbers, underscores, and hyphens')
        return v
    
    @field_validator('password')
    @classmethod
    def validate_password_strength(cls, v):
        """
        Enforce strong password requirements:
        - At least 12 characters
        - At least one uppercase letter
        - At least one lowercase letter
        - At least one digit
        - At least one special character
        """
        if len(v) < 12:
            raise ValueError('Password must be at least 12 characters')
        if not re.search(r'[A-Z]', v):
            raise ValueError('Password must contain at least one uppercase letter')
        if not re.search(r'[a-z]', v):
            raise ValueError('Password must contain at least one lowercase letter')
        if not re.search(r'[0-9]', v):
            raise ValueError('Password must contain at least one digit')
        if not re.search(r'[!@#$%^&*()_+\-=\[\]{};:,.<>?]', v):
            raise ValueError('Password must contain at least one special character')
        return v


# ============================================================================
# 5. AUDIT LOGGING
# ============================================================================

from logging import getLogger, StreamHandler, Formatter
from datetime import datetime

def setup_auth_audit_log():
    """Setup dedicated audit log for authentication events"""
    
    audit_logger = getLogger("auth_audit")
    
    # File handler for audit log
    handler = StreamHandler()
    formatter = Formatter(
        '%(asctime)s - AUTH_AUDIT - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    handler.setFormatter(formatter)
    audit_logger.addHandler(handler)
    audit_logger.setLevel("INFO")
    
    return audit_logger

auth_audit = setup_auth_audit_log()

# Usage in login endpoint:
# auth_audit.info(f"LOGIN_SUCCESS | user={user.username} | role={user.role} | ip={request.client.host}")
# auth_audit.warning(f"LOGIN_FAILED | attempt_user={username} | ip={request.client.host}")
# auth_audit.warning(f"ACCOUNT_LOCKED | user={user.username} | reason=max_attempts | ip={request.client.host}")


# ============================================================================
# 6. ENVIRONMENT CONFIGURATION
# ============================================================================

# .env.local (NOT COMMITTED TO GIT)
"""
DATABASE_URL=postgresql://user:password@localhost/artikle_db
JWT_SECRET_KEY=your-very-long-random-secret-key-min-32-chars-use-openssl-rand-hex-16
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_HOURS=24
REFRESH_TOKEN_EXPIRE_DAYS=7

SUPERADMIN_USERNAME=admin_prod
SUPERADMIN_EMAIL=admin@yourcompany.com
SUPERADMIN_PASSWORD=generate-with-openssl-rand-base64-32

MAX_LOGIN_ATTEMPTS=5
LOCKOUT_DURATION_MINUTES=15
PASSWORD_EXPIRY_DAYS=90

CORS_ORIGINS=https://yourdomain.com,https://www.yourdomain.com
DEBUG=false
"""

# .gitignore (add these)
"""
.env
.env.local
.env.*.local
*.key
*.pem
"""


# ============================================================================
# 7. PRODUCTION CHECKLIST
# ============================================================================

"""
BEFORE DEPLOYING TO PRODUCTION:

Security:
- [ ] Change default superadmin password
- [ ] Set strong JWT_SECRET_KEY (use: python -c "import secrets; print(secrets.token_hex(32))")
- [ ] Enable HTTPS/TLS for all endpoints
- [ ] Set CORS_ORIGINS to specific domain (not "*")
- [ ] Enable account lockout (5 attempts, 15 min lockout)
- [ ] Enable password expiry (90 days)
- [ ] Enable audit logging for auth events

Database:
- [ ] Use PostgreSQL (not SQLite)
- [ ] Enable SSL connections
- [ ] Regular backups enabled
- [ ] SQL injection prevention (using ORM)

Deployment:
- [ ] Environment variables in .env.local (not in code)
- [ ] Run init_db.py once at startup
- [ ] Set DEBUG=false
- [ ] Enable request logging
- [ ] Monitor failed login attempts
- [ ] Alert on superadmin login

Testing:
- [ ] Test login with correct credentials
- [ ] Test login with wrong password (verify lockout after 5 attempts)
- [ ] Test password expiry enforcement
- [ ] Test role-based access control
- [ ] Test token expiry
- [ ] Test token refresh
- [ ] Test account deactivation
"""
