from fastapi import FastAPI, File, UploadFile, Form, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import fitz  # PyMuPDF
import os
from typing import Optional, List
import tempfile
import time
import json
import uuid
import re
from dotenv import load_dotenv
from merge_layers import merge_and_purge_layers

# Load environment variables
load_dotenv()

# Security
security = HTTPBearer()

# API Key authentication - require API_KEY environment variable
API_KEY = os.environ.get("API_KEY")
if not API_KEY:
    raise ValueError("API_KEY environment variable is required for service authentication")

def verify_api_key(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if credentials.credentials != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid API key")
    return credentials.credentials

# Environment variables and configuration
APP_CONFIG = {
    "PREVIEW_MODE_DEFAULT": os.environ.get("PREVIEW_MODE_DEFAULT", "True").lower() == "true",
    "MAX_PREVIEW_PAGES": int(os.environ.get("MAX_PREVIEW_PAGES", "4")),
    "FILE_SIZE_LIMIT_MB": int(os.environ.get("FILE_SIZE_LIMIT_MB", "100")),
    "CLEANUP_DELAY_SECONDS": int(os.environ.get("CLEANUP_DELAY_SECONDS", "300")),  # 5 minutes
    "CLEANUP_INTERVAL_SECONDS": int(os.environ.get("CLEANUP_INTERVAL_SECONDS", "300")),  # 5 minutes
    "FILE_RETENTION_SECONDS": int(os.environ.get("FILE_RETENTION_SECONDS", "3600")),  # 1 hour
}

print("PDF Worker Service - App configuration loaded:")
for key, value in APP_CONFIG.items():
    print(f"  {key}: {value}")

# Function to sanitize filenames
def sanitize_filename(filename: str, max_length: int = 32) -> str:
    """Sanitize filename by removing unsafe characters and truncating length."""
    # Remove file extension and path
    basename = os.path.splitext(os.path.basename(filename))[0]
    
    # Replace unsafe characters with underscore
    safe_name = re.sub(r'[^\w\-\. ]', '_', basename)
    
    # Remove multiple spaces/underscores
    safe_name = re.sub(r'[\s_]+', '_', safe_name)
    
    # Truncate to max_length
    safe_name = safe_name[:max_length]
    
    # Remove leading/trailing underscores
    safe_name = safe_name.strip('_')
    
    # Return fallback if empty
    return safe_name or 'document'


app = FastAPI(title="PDF Worker Service", version="1.0.0")

# Configure CORS - allow Service A to call us
CORS_ORIGINS = os.environ.get("CORS_ORIGINS", "http://localhost:3000,http://localhost:3001").split(",")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
async def health_check():
    """Health check endpoint for Service A to verify Service B is running"""
    return {
        "status": "healthy",
        "service": "pdf-worker",
        "version": "1.0.0",
        "timestamp": time.time()
    }

@app.post("/process-pdf")
async def process_pdf(file: UploadFile, api_key: str = Depends(verify_api_key)):
    try:
        print(f"\n[PDF Worker] Analyzing file: {file.filename}")
        
        if not file.filename.lower().endswith('.pdf'):
            return {
                "status": "error",
                "message": "File must be a PDF"
            }

        # Create a temporary file to store the upload
        with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as tmp_file:
            content = await file.read()
            tmp_file.write(content)
            tmp_path = tmp_file.name
            print(f"[PDF Worker] Saved to temporary file: {tmp_path}")

        # Open the PDF with PyMuPDF
        print("[PDF Worker] Opening PDF with PyMuPDF")
        doc = fitz.open(tmp_path)
        
        # Get layers (Optional Content Groups in PDF terms)
        layers = []
        try:
            pdf_layers = doc.get_ocgs()
            if pdf_layers:
                # Handle different PyMuPDF versions and return formats
                if isinstance(pdf_layers, dict):
                    # Newer PyMuPDF versions return a dictionary
                    layers = [info.get('name', '') for info in pdf_layers.values() if info.get('name')]
                else:
                    # Some versions might return a list of tuples or other formats
                    for layer in pdf_layers:
                        if isinstance(layer, tuple) and len(layer) > 0:
                            layers.append(layer[0])  # layer[0] is the name
                        elif hasattr(layer, 'name'):
                            layers.append(layer.name)
                        elif isinstance(layer, str):
                            layers.append(layer)
        except Exception as layer_error:
            print(f"[PDF Worker] Warning: Could not get layers: {str(layer_error)}")
            
        # Check if layers were found
        if len(layers) == 0:
            doc.close()
            os.unlink(tmp_path)
            return {
                "status": "error",
                "message": "No layers were found in the uploaded PDF"
            }

        info = {
            "pageCount": doc.page_count,
            "metadata": doc.metadata,
            "layers": layers,
            "layerCount": len(layers)
        }

        doc.close()
        os.unlink(tmp_path)  # Clean up temporary file

        return {
            "status": "success",
            "message": "PDF analyzed successfully",
            "info": info
        }

    except Exception as e:
        print(f"[PDF Worker] Error processing PDF: {str(e)}")
        import traceback
        traceback.print_exc()
        return {
            "status": "error",
            "message": f"Error processing PDF: {str(e)}"
        }

@app.post("/merge-layers")
async def merge_pdf_layers(
    file: UploadFile,
    preview_only: bool = None,
    layer_names: Optional[List[str]] = Form([]),
    api_key: str = Depends(verify_api_key)
):
    # Use the provided preview_only value or fall back to the environment default
    if preview_only is None:
        preview_only = APP_CONFIG["PREVIEW_MODE_DEFAULT"]
    
    try:
        print(f"\n[PDF Worker] Processing file with layer merging: {file.filename}, preview_only: {preview_only}")
        
        if not file.filename.lower().endswith('.pdf'):
            return {
                "success": False,
                "message": "File must be a PDF"
            }

        # Create temporary files for input and output
        with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as input_tmp:
            content = await file.read()
            input_tmp.write(content)
            input_path = input_tmp.name
            print(f"[PDF Worker] Saved to temporary input file: {input_path}")

        # Create paths for full and preview versions
        full_output_path = input_path.replace('.pdf', '_full.pdf')
        preview_output_path = input_path.replace('.pdf', '_preview.pdf')
        
        # Process the PDF using your existing module to create the full version
        print(f"[PDF Worker] Processing full version of the PDF")
        success = merge_and_purge_layers(input_path, full_output_path, layer_names)
        
        if not success:
            return {
                "success": False,
                "message": "Failed to merge PDF layers. Check server logs for details."
            }
        
        # Create the preview version by limiting the full version to first few pages
        print(f"[PDF Worker] Creating preview version with first {APP_CONFIG['MAX_PREVIEW_PAGES']} pages")
        doc = fitz.open(full_output_path)
        
        # Store the full document page count before closing
        full_page_count = doc.page_count
        
        # For the preview version, we need to preserve layer information
        # To avoid the "save to original must be incremental" error,
        # we'll use a temporary intermediate file path
        
        # Determine how many pages to keep
        max_pages = min(APP_CONFIG["MAX_PREVIEW_PAGES"], full_page_count)
        print(f"[PDF Worker] Keeping first {max_pages} pages and deleting the rest")
        
        # Create a copy with a different filename to avoid the "save to original" error
        preview_temp_path = preview_output_path + ".temp"
        doc.save(preview_temp_path)
        doc.close()  # Close the full document after saving the temp copy
        
        # Open the temp copy and remove extra pages
        preview_doc = fitz.open(preview_temp_path)
        
        # Remove pages from the end (to avoid index shifting issues)
        for i in range(preview_doc.page_count - 1, max_pages - 1, -1):
            preview_doc.delete_page(i)
        
        # Save the modified preview document to the final preview path
        preview_doc.save(preview_output_path)
        preview_doc.close()
        
        # Clean up the temporary file
        os.unlink(preview_temp_path)
        
        # Use the requested version (full or preview) for metadata and download URL
        output_path = preview_output_path if preview_only else full_output_path
        output_doc = fitz.open(output_path)
        
        # Get layers from the current output document
        layers = []
        try:
            pdf_layers = output_doc.get_ocgs()
            if pdf_layers:
                # Handle different PyMuPDF versions and return formats
                if isinstance(pdf_layers, dict):
                    # Newer PyMuPDF versions return a dictionary
                    layers = [info.get('name', '') for info in pdf_layers.values() if info.get('name')]
                else:
                    # Some versions might return a list of tuples or other formats
                    for layer in pdf_layers:
                        if isinstance(layer, tuple) and len(layer) > 0:
                            layers.append(layer[0])  # layer[0] is the name
                        elif hasattr(layer, 'name'):
                            layers.append(layer.name)
                        elif isinstance(layer, str):
                            layers.append(layer)
        except Exception as layer_error:
            print(f"[PDF Worker] Warning: Could not get layers: {str(layer_error)}")
            
        # Get metadata from the current output document
        info = {
            "pageCount": output_doc.page_count,
            "metadata": output_doc.metadata,
            "layers": layers,
            "preview": preview_only,
            "fullPageCount": full_page_count  # Use the stored full page count
        }
        
        # Close documents
        output_doc.close()

        # Generate unique ID for the internal file tracking
        file_id = str(uuid.uuid4())

        # Generate more user-friendly filenames for downloads
        base_filename = sanitize_filename(file.filename)
        # For internal storage - use UUID for uniqueness and tracking
        internal_full_filename = f"{file_id}_full.pdf"
        internal_preview_filename = f"{file_id}_preview.pdf"
        # For downloads - use sanitized original name
        download_full_filename = f"{base_filename}_full.pdf"
        download_preview_filename = f"{base_filename}_preview.pdf"

        # Move files to their final paths - still using UUID for internal tracking
        full_final_path = os.path.join(tempfile.gettempdir(), internal_full_filename)
        preview_final_path = os.path.join(tempfile.gettempdir(), internal_preview_filename)

        os.rename(full_output_path, full_final_path)
        os.rename(preview_output_path, preview_final_path)
        
        # Remove the input file
        os.unlink(input_path)
        
        # Return the information about the processed file including both download URLs
        return {
            "success": True,
            "message": "PDF layers successfully merged",
            "info": info,
            "downloadUrl": f"/download/{internal_preview_filename if preview_only else internal_full_filename}?name={download_preview_filename if preview_only else download_full_filename}",
            "previewUrl": f"/download/{internal_preview_filename}?name={download_preview_filename}",
            "fullUrl": f"/download/{internal_full_filename}?name={download_full_filename}",
            "fileId": file_id
        }
        
    except Exception as e:
        print(f"[PDF Worker] Error processing PDF layers: {str(e)}")
        import traceback
        traceback.print_exc()
        return {
            "success": False,
            "message": f"Error merging PDF layers: {str(e)}"
        }

# Keep track of temporary files that need to be cleaned up
temp_files_to_cleanup = {}

# Add a shutdown event to clean up any remaining files
@app.on_event("shutdown")
async def cleanup_on_shutdown():
    from fastapi.concurrency import run_in_threadpool
    print("[PDF Worker] Server shutting down, cleaning up temporary files...")
    
    for file_path in list(temp_files_to_cleanup.keys()):
        try:
            if os.path.exists(file_path):
                await run_in_threadpool(os.unlink, file_path)
                print(f"[PDF Worker] Shutdown cleanup: Deleted temporary file: {file_path}")
        except Exception as e:
            print(f"[PDF Worker] Error deleting file during shutdown {file_path}: {str(e)}")
    
    # Clear the dictionary
    temp_files_to_cleanup.clear()

# Add a scheduled task to clean up files after a certain time
@app.on_event("startup")
async def setup_cleanup_task():
    # This import is local to avoid issues with circular imports
    from fastapi.concurrency import run_in_threadpool
    import asyncio
    
    async def cleanup_old_files():
        while True:
            await asyncio.sleep(APP_CONFIG["CLEANUP_INTERVAL_SECONDS"])  # Clean up periodically
            current_time = time.time()
            files_to_remove = []
            
            for file_path, timestamp in list(temp_files_to_cleanup.items()):
                if current_time - timestamp > APP_CONFIG["FILE_RETENTION_SECONDS"]:  # Files older than retention period
                    files_to_remove.append(file_path)
            
            for file_path in files_to_remove:
                try:
                    if os.path.exists(file_path):
                        await run_in_threadpool(os.unlink, file_path)
                        print(f"[PDF Worker] Cleanup task deleted temporary file: {file_path}")
                except Exception as e:
                    print(f"[PDF Worker] Error cleaning up file {file_path}: {str(e)}")
                finally:
                    temp_files_to_cleanup.pop(file_path, None)
    
    # Start the background cleanup task
    asyncio.create_task(cleanup_old_files())

# Add a download endpoint to retrieve the processed file
@app.get("/download/{filename}")
async def download_file(filename: str, name: str = None, api_key: str = Depends(verify_api_key)):
    from fastapi.concurrency import run_in_threadpool
    import asyncio
    
    file_path = os.path.join(tempfile.gettempdir(), filename)
    if os.path.exists(file_path):
        # Add the file to our cleanup dictionary with current timestamp
        temp_files_to_cleanup[file_path] = time.time()
        
        # Use the user-friendly name if provided, otherwise use the original filename
        download_filename = name if name else filename
        
        # Instead of immediate cleanup, let the scheduled task handle it
        # This allows users to download the file multiple times if needed
        # The file will be cleaned up after FILE_RETENTION_SECONDS
        
        print(f"[PDF Worker] File {filename} will be available for {APP_CONFIG['FILE_RETENTION_SECONDS']} seconds")
        
        return FileResponse(
            path=file_path,
            filename=download_filename,   # This is what the user sees when downloading
            media_type="application/pdf"
        )
    else:
        return {
            "success": False,
            "message": "File not found"
        }
