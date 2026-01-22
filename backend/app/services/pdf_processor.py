import os
import uuid
import logging
import re
from typing import List, Tuple, Optional
import fitz  # PyMuPDF
from app.config import settings

logger = logging.getLogger(__name__)

# Simple regex-based token counter (faster than character counting)
TOKEN_PATTERN = re.compile(r'\b\w+\b')

class PDFProcessor:
    def __init__(self):
        self.upload_dir = settings.UPLOAD_DIR
        os.makedirs(self.upload_dir, exist_ok=True)
    
    def save_uploaded_file(self, file, filename: str) -> Tuple[str, str]:
        """Save uploaded file with unique filename"""
        # Generate unique filename
        file_ext = os.path.splitext(filename)[1]
        unique_filename = f"{uuid.uuid4()}{file_ext}"
        file_path = os.path.join(self.upload_dir, unique_filename)
        
        # Save file
        with open(file_path, "wb") as buffer:
            buffer.write(file.read())
        
        # Get file size
        file_size = os.path.getsize(file_path)
        
        logger.info(f"Saved uploaded file: {unique_filename} ({file_size} bytes)")
        return unique_filename, file_path, file_size
    
    def extract_text_from_pdf(self, file_path: str) -> Tuple[str, List[Tuple[str, int]]]:
        """Extract text from PDF with page numbers using PyMuPDF"""
        text_parts = []
        try:
            doc = fitz.open(file_path)
            for page_num, page in enumerate(doc, start=1):
                text = page.get_text("text", sort=False).strip()
                if text:
                    text_parts.append((text, page_num))
            doc.close()

            if not text_parts:
                raise ValueError("No text could be extracted from PDF")

            logger.info(f"Extracted text from PDF using PyMuPDF: {len(text_parts)} pages")
            full_text = "\n\n".join([text for text, _ in text_parts])
            return full_text, text_parts
        except Exception as e:
            logger.error(f"Failed to extract text from PDF: {e}")
            raise
    
    def chunk_text(self, text: str, page_parts: List[Tuple[str, int]] = None) -> List[Tuple[str, Optional[int]]]:
        """Split text into chunks with recursive splitting and overlap"""
        chunks: List[Tuple[str, Optional[int]]] = []
        chunk_size = settings.CHUNK_SIZE
        overlap_tokens = max(0, settings.CHUNK_OVERLAP)

        if page_parts:
            for page_text, page_num in page_parts:
                page_chunks = self._chunk_page_text(page_text, chunk_size, overlap_tokens)
                chunks.extend([(chunk, page_num) for chunk in page_chunks])
        else:
            chunks = [(chunk, None) for chunk in self._chunk_page_text(text, chunk_size, overlap_tokens)]

        logger.info(f"Created {len(chunks)} text chunks (recursive)")
        return chunks

    def _chunk_page_text(self, text: str, chunk_size: int, overlap_tokens: int) -> List[str]:
        units = [p.strip() for p in text.split("\n\n") if p.strip()]
        chunks: List[str] = []
        current_chunk = ""
        current_tokens = 0

        def flush_chunk():
            nonlocal current_chunk, current_tokens
            if current_chunk:
                chunks.append(current_chunk.strip())
                if overlap_tokens > 0:
                    overlap_text = self._get_overlap_text(current_chunk, overlap_tokens)
                    current_chunk = overlap_text
                    current_tokens = self.estimate_tokens(current_chunk)
                else:
                    current_chunk = ""
                    current_tokens = 0

        for unit in units:
            for part in self._split_unit(unit, chunk_size):
                part_tokens = self.estimate_tokens(part)
                if current_tokens + part_tokens > chunk_size and current_chunk:
                    flush_chunk()
                if current_chunk:
                    current_chunk += "\n\n" + part
                else:
                    current_chunk = part
                current_tokens += part_tokens

        if current_chunk:
            chunks.append(current_chunk.strip())

        return chunks

    def _split_unit(self, text: str, chunk_size: int) -> List[str]:
        if self.estimate_tokens(text) <= chunk_size:
            return [text]

        sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', text) if s.strip()]
        if sentences and max(self.estimate_tokens(s) for s in sentences) <= chunk_size:
            return sentences

        words = text.split()
        chunks = []
        current = []
        current_tokens = 0
        for word in words:
            word_tokens = self.estimate_tokens(word)
            if current_tokens + word_tokens > chunk_size and current:
                chunks.append(" ".join(current))
                current = [word]
                current_tokens = word_tokens
            else:
                current.append(word)
                current_tokens += word_tokens
        if current:
            chunks.append(" ".join(current))
        return chunks

    def _get_overlap_text(self, text: str, overlap_tokens: int) -> str:
        words = text.split()
        if not words or overlap_tokens <= 0:
            return ""
        overlap = words[-overlap_tokens:]
        return " ".join(overlap)
    
    def estimate_tokens(self, text: str) -> int:
        """Fast token estimation using regex (more accurate than char count)"""
        # Count words as a better approximation of tokens
        words = len(TOKEN_PATTERN.findall(text))
        # Add 30% for punctuation/special tokens
        return max(1, int(words * 1.3))

pdf_processor = PDFProcessor()
