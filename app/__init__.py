"""TradeBattle: a private weekly paper-trading competition scoreboard.

Module map (each is importable without the web layer, see ROADMAP.md):
    config      environment-driven settings
    db, models  SQLAlchemy engine/session and tables
    storage     capture storage interface (local disk or S3-compatible)
    quality     input quality gate for uploaded images
    video       ffmpeg frame sampling and perceptual-hash deduplication
    gemini      thin Gemini REST client (vision extraction + text)
    extraction  extraction schema/instruction, normalisation, two-pass compare
    checks      duplicate detection and arithmetic cross-checks (pure Python)
    scoring     return_pct, FIFO pairing, per-trade stats, season table
    review      AI weekly review prompt and call
    services    orchestration used by the routes in main.py
"""
