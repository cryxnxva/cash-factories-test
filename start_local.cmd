@echo off
rem Windows launcher: sqlite demo database + uvicorn (no Docker/make needed)
set DATABASE_URL=sqlite:///./demo.db
cd /d "%~dp0"
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
