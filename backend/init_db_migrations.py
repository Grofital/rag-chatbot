#!/usr/bin/env python3
"""
Database migration script to add new columns for the perfect RAG architecture.
This handles the schema updates without losing existing data.
"""

import sys
from sqlalchemy import inspect, text, Column, String, Integer, text as sql_text
from app.database import engine, SessionLocal
from app.models.document import Document, DocumentChunk
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def migrate_database():
    """Apply database migrations"""
    
    logger.info("Starting database migrations...")
    
    try:
        # Create all tables if they don't exist
        from app.models.user import User
        from app.models.chat_history import ChatHistory
        
        # Import all models to register them
        from app.models import document, user, chat_history
        
        # Create tables
        from app.database import Base
        Base.metadata.create_all(bind=engine)
        logger.info("✓ Base tables created/verified")
        
        # Add new columns to Document if they don't exist
        with engine.begin() as conn:
            inspector = inspect(conn)
            
            # Check Document table columns
            document_cols = {col['name'] for col in inspector.get_columns('documents')}
            if 'status' not in document_cols:
                logger.info("Adding 'status' column to documents...")
                conn.execute(text(
                    "ALTER TABLE documents ADD COLUMN status VARCHAR DEFAULT 'pending'"
                ))
                conn.execute(text(
                    "ALTER TABLE documents ADD COLUMN processing_error TEXT"
                ))
                logger.info("✓ Status columns added to documents")
            else:
                logger.info("✓ Status columns already exist in documents")
            
            # Check DocumentChunk table columns
            chunk_cols = {col['name'] for col in inspector.get_columns('document_chunks')}
            if 'content_hash' not in chunk_cols:
                logger.info("Adding new columns to document_chunks...")
                conn.execute(text(
                    "ALTER TABLE document_chunks ADD COLUMN content_hash VARCHAR"
                ))
                conn.execute(text(
                    "ALTER TABLE document_chunks ADD COLUMN char_start INTEGER"
                ))
                conn.execute(text(
                    "ALTER TABLE document_chunks ADD COLUMN char_end INTEGER"
                ))
                logger.info("✓ New columns added to document_chunks")
            else:
                logger.info("✓ New columns already exist in document_chunks")
        
        logger.info("✅ Database migrations complete!")
        return True
        
    except Exception as e:
        logger.error(f"❌ Migration failed: {e}", exc_info=True)
        return False

if __name__ == "__main__":
    success = migrate_database()
    sys.exit(0 if success else 1)
