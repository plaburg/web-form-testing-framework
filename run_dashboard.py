#!/usr/bin/env python3
"""Start the web tester UI (http://127.0.0.1:5050/)."""
import os
import subprocess
import sys

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai-form-test-framework", "app_ui", "app.py")
sys.exit(subprocess.run([sys.executable, APP] + sys.argv[1:]).returncode)
