#!/bin/bash
# ClawRAG — Start/Stop fuer die FastAPI Middleware
cd "$(dirname "$(readlink -f "$0")")" || exit 1
PID_FILE="clawrag.pid"

start() {
    if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
        echo "Laeuft schon (PID $(cat "$PID_FILE"))"
        exit 0
    fi
    source venv/bin/activate
    nohup uvicorn main:app --host 0.0.0.0 --port 8090 > clawrag.log 2>&1 &
    echo $! > "$PID_FILE"
    sleep 2
    echo "Gestartet (PID $(cat "$PID_FILE"))"
}

stop() {
    if [ -f "$PID_FILE" ]; then
        kill "$(cat "$PID_FILE")" 2>/dev/null
        rm -f "$PID_FILE"
        echo "Gestoppt"
    else
        pkill -f "uvicorn main:app" 2>/dev/null
        echo "Gestoppt (per pkill)"
    fi
}

case "$1" in
    start) start ;;
    stop) stop ;;
    restart) stop; sleep 1; start ;;
    *) echo "Nutzung: $0 {start|stop|restart}" ;;
esac
