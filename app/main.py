# app/main.py
from dotenv import load_dotenv

# Load environment variables from .env file at the very start of the application
load_dotenv()

from fastapi import FastAPI, Response
from app.routes import documents as text_processing_router

# Now that variables are loaded, the rest of the app can be initialized safely
app = FastAPI(title="LLM-Powered PII Identity Resolution and Masking API")
app.include_router(text_processing_router.router, prefix="/text", tags=["Document Processing"])

# Dummy endpoint to resolve browser error
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)

@app.get("/")
def read_root():
    return {"message": "Welcome to the PII Identity Resolution and Masking API"}