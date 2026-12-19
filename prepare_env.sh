#!/bin/bash
if ! command -v python3 &> /dev/null; then
    echo "Error: python3 is not installed. Please install it to continue."
    exit 1
fi
if [ ! -d "venv" ]; then
    echo "First-time setup: Creating virtual environment..."
    python3 -m venv venv
fi
source venv/bin/activate

REQUIREMENTS_STAMP="venv/.requirements_installed"
if [ ! -f "$REQUIREMENTS_STAMP" ] || [ requirements.txt -nt "$REQUIREMENTS_STAMP" ]; then
    echo "Installing Python dependencies..."
    python3 -m pip install -r requirements.txt
    touch "$REQUIREMENTS_STAMP"
else
    echo "Dependencies already up to date."
fi
if [ ! -f .env ]; then
    echo "Creating .env file from template..."
    cp .env.example .env
fi
