"""FastAPI application for Voronode invoice processing."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.core.config import settings
from backend.core.db import open_pool, close_pool, init_db
from voronode_logging import VoronodeLogger, CorrelationMiddleware, get_logger

VoronodeLogger.configure("voronode-api", level=settings.log_level, env=settings.env)

logger = get_logger(__name__)

from backend.api.routes import router
from backend.graph.client import close_shared_neo4j_client

# Create FastAPI app
app = FastAPI(
    title="Voronode Invoice Processing API",
    description="Autonomous Financial Risk & Compliance System - Invoice Intelligence",
    version="0.2.0",
)

# Correlation ID propagation + HTTP request logging
app.add_middleware(CorrelationMiddleware)


def add_cors(target: FastAPI, origins: list[str]) -> None:
    """Allow browsers on origins to call the API; with none, add no CORS at all."""
    if not origins:
        return
    target.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )


# Configure CORS
add_cors(app, settings.cors_allowed_origins)

# Include API routes
app.include_router(router, prefix="/api")


@app.on_event("startup")
async def startup_event():
    """Run on application startup."""
    logger.info("voronode_api_starting", version="0.2.0")
    open_pool()
    init_db()
    logger.info("db_pool_ready")


@app.on_event("shutdown")
async def shutdown_event():
    """Run on application shutdown."""
    logger.info("voronode_api_shutting_down")
    try:
        close_pool()
    finally:
        close_shared_neo4j_client()


# Root endpoint
@app.get("/")
async def root():
    """Root endpoint."""
    return {
        "name": "Voronode Invoice Processing API",
        "version": "0.2.0",
        "status": "running",
    }
