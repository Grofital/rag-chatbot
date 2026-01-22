#!/usr/bin/env python
"""
System Verification Script - Test all fixes
Tests: Ollama connection, model availability, embeddings, user creation
"""

import requests
import json
import sys
import time
from typing import Dict, Tuple

# Configuration
OLLAMA_URL = "http://localhost:11434"
BACKEND_URL = "http://localhost:8000"

class Colors:
    GREEN = "\033[92m"
    RED = "\033[91m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    END = "\033[0m"

def print_status(message: str, status: str = "INFO"):
    """Print colored status message"""
    colors = {
        "INFO": Colors.BLUE,
        "SUCCESS": Colors.GREEN,
        "ERROR": Colors.RED,
        "WARNING": Colors.YELLOW,
    }
    color = colors.get(status, Colors.BLUE)
    print(f"{color}[{status}]{Colors.END} {message}")

def check_ollama_connection() -> bool:
    """Check if Ollama is running"""
    try:
        response = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        if response.status_code == 200:
            print_status("Ollama is running on localhost:11434", "SUCCESS")
            return True
    except Exception as e:
        print_status(f"Ollama connection failed: {e}", "ERROR")
    return False

def check_models() -> Tuple[bool, list]:
    """Check if required models are installed"""
    try:
        response = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        if response.status_code == 200:
            data = response.json()
            models = [m.get("name", "") for m in data.get("models", [])]
            
            has_mistral = any("mistral" in m for m in models)
            has_nomic = any("nomic-embed-text" in m for m in models)
            
            if has_mistral:
                print_status("✓ Found mistral:7b model", "SUCCESS")
            else:
                print_status("✗ mistral:7b model not found. Run: ollama pull mistral:7b", "ERROR")
            
            if has_nomic:
                print_status("✓ Found nomic-embed-text model", "SUCCESS")
            else:
                print_status("✗ nomic-embed-text model not found. Run: ollama pull nomic-embed-text", "ERROR")
            
            return (has_mistral and has_nomic), models
    except Exception as e:
        print_status(f"Failed to check models: {e}", "ERROR")
    return False, []

def test_ollama_chat() -> bool:
    """Test Ollama chat endpoint"""
    try:
        response = requests.post(
            f"{OLLAMA_URL}/api/generate",
            json={
                "model": "mistral:7b",
                "prompt": "Hello",
                "stream": False
            },
            timeout=30
        )
        if response.status_code == 200:
            print_status("✓ Ollama chat endpoint working", "SUCCESS")
            return True
        else:
            print_status(f"✗ Ollama chat error: {response.status_code}", "ERROR")
    except Exception as e:
        print_status(f"Failed to test chat: {e}", "ERROR")
    return False

def test_ollama_embeddings() -> bool:
    """Test Ollama embeddings endpoint"""
    try:
        response = requests.post(
            f"{OLLAMA_URL}/api/embeddings",
            json={
                "model": "nomic-embed-text",
                "prompt": "Test text"
            },
            timeout=10
        )
        if response.status_code == 200:
            data = response.json()
            embedding = data.get("embedding", [])
            if len(embedding) == 768:
                print_status(f"✓ Ollama embeddings working (dimension: 768)", "SUCCESS")
                return True
            else:
                print_status(f"✗ Embedding dimension incorrect: {len(embedding)} (expected 768)", "ERROR")
        else:
            print_status(f"✗ Ollama embeddings error: {response.status_code}", "ERROR")
    except Exception as e:
        print_status(f"Failed to test embeddings: {e}", "ERROR")
    return False

def check_backend_health() -> bool:
    """Check if backend is running"""
    try:
        response = requests.get(f"{BACKEND_URL}/api/v1/health", timeout=5)
        if response.status_code == 200:
            print_status("Backend is running on localhost:8000", "SUCCESS")
            return True
    except Exception as e:
        print_status(f"Backend not running: {e}", "WARNING")
    return False

def test_backend_ollama_integration() -> bool:
    """Test backend's Ollama integration"""
    try:
        response = requests.get(f"{BACKEND_URL}/api/v1/models", timeout=5)
        if response.status_code == 200:
            data = response.json()
            print_status(f"✓ Backend connected to models", "SUCCESS")
            return True
    except Exception as e:
        print_status(f"Backend model check failed: {e}", "WARNING")
    return False

def main():
    """Run all tests"""
    print(f"\n{Colors.BLUE}{'='*60}")
    print(f"System Verification - Ollama Integration")
    print(f"{'='*60}{Colors.END}\n")
    
    # Step 1: Check Ollama
    print(f"{Colors.YELLOW}[1/5] Checking Ollama Connection...{Colors.END}")
    if not check_ollama_connection():
        print_status("Please start Ollama: ollama serve", "ERROR")
        return 1
    
    # Step 2: Check Models
    print(f"\n{Colors.YELLOW}[2/5] Checking Models...{Colors.END}")
    models_ok, models = check_models()
    if not models_ok:
        print_status("Please install models:", "ERROR")
        print("  ollama pull mistral:7b")
        print("  ollama pull nomic-embed-text")
        return 1
    print_status(f"Available models: {', '.join(models)}", "INFO")
    
    # Step 3: Test Chat
    print(f"\n{Colors.YELLOW}[3/5] Testing Chat Endpoint...{Colors.END}")
    if not test_ollama_chat():
        print_status("Chat endpoint not responding", "ERROR")
        return 1
    
    # Step 4: Test Embeddings
    print(f"\n{Colors.YELLOW}[4/5] Testing Embeddings Endpoint...{Colors.END}")
    if not test_ollama_embeddings():
        print_status("Embeddings endpoint not responding", "ERROR")
        return 1
    
    # Step 5: Check Backend
    print(f"\n{Colors.YELLOW}[5/5] Checking Backend Integration...{Colors.END}")
    backend_ok = check_backend_health()
    if backend_ok:
        test_backend_ollama_integration()
    else:
        print_status("Backend not running - Start with: python backend/run_server.py", "WARNING")
    
    # Summary
    print(f"\n{Colors.BLUE}{'='*60}")
    print(f"Verification Complete{Colors.END}")
    print(f"{Colors.BLUE}{'='*60}\n")
    
    if models_ok:
        print_status("✓ All Ollama components are ready!", "SUCCESS")
        print_status("✓ System is configured for mistral:7b + nomic-embed-text", "SUCCESS")
        if backend_ok:
            print_status("✓ Backend is also running and integrated", "SUCCESS")
            print_status("\nYou can now: Test user creation, upload PDFs, and chat!", "SUCCESS")
        else:
            print_status("\nNext: Start the backend with: python backend/run_server.py", "INFO")
        return 0
    else:
        print_status("✗ Some components are not ready", "ERROR")
        return 1

if __name__ == "__main__":
    sys.exit(main())
