@echo off
echo Starting FlagPilot Controller (FastAPI on Port 8000)...
start "FlagPilot Controller (:8000)" cmd /k "python -m uvicorn controller.main:app --host 127.0.0.1 --port 8000 --reload"

timeout /t 3 /nobreak >nul

echo Starting FlagPilot Dashboard (Next.js on Port 3000)...
start "FlagPilot Dashboard (:3000)" cmd /k "cd dashboard && npm run dev -- -p 3000"

echo Both services started!
echo Open your browser at: http://localhost:3000
