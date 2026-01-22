import asyncio
import logging
from typing import Dict, Any
from concurrent.futures import ThreadPoolExecutor

from app.services.ingestion_pipeline import process_document

logger = logging.getLogger(__name__)

# Thread pool for parallel operations
executor = ThreadPoolExecutor(max_workers=4)

class BackgroundTaskManager:
    """Manager for background processing tasks"""
    
    def __init__(self):
        self.processing_tasks: Dict[int, asyncio.Task] = {}
        logger.info("Background task manager initialized")
    
    async def process_document_async(self, document_id: int, user_id: int):
        """Process document asynchronously via ingestion pipeline"""
        try:
            await asyncio.get_event_loop().run_in_executor(
                executor,
                process_document,
                document_id,
                user_id
            )
        finally:
            if document_id in self.processing_tasks:
                del self.processing_tasks[document_id]
    
    def start_processing(self, document_id: int, user_id: int):
        """Start background processing for a document"""
        try:
            # Try to get the running event loop
            loop = asyncio.get_running_loop()
            task = asyncio.create_task(self.process_document_async(document_id, user_id))
            self.processing_tasks[document_id] = task
            return task
        except RuntimeError:
            # No running event loop, create one in a new thread
            import threading
            def run_in_thread():
                new_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(new_loop)
                try:
                    new_loop.run_until_complete(self.process_document_async(document_id, user_id))
                finally:
                    new_loop.close()
            
            thread = threading.Thread(target=run_in_thread, daemon=True)
            thread.start()
            logger.info(f"Started background processing for document {document_id} in separate thread")
            return None

# Global instance
background_task_manager = BackgroundTaskManager()
