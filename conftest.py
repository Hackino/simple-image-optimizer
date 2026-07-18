import os
import sys

# make the top-level modules (optimizer, app) importable from tests/
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
