#!/usr/bin/env python3
"""Live Dashboard - Refresh 5s with all KPIs and assets."""

import os
import time
import sys
import random
sys.path.insert(0, '/Users/tajuddinmohammed/Desktop/trading_system')

from utils.simulator import SimulatedBroker
from config.settings import Settings

def clear_screen():
    os.system('clear' if os.name == 'posix' else 'cls')

def main():
    settings = Settings()
    broker = SimulatedBroker(('V', 'MA'), {'V': 1.085, 'MA': 1.265})
    broker.connect()
    
    tick = 0
    while True:
        clear_screen()
        
        # Simulate tick
        prices
