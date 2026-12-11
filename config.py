# ./discord-radio-bot-modular/config.py

import os
from dotenv import load_dotenv
import discord
import logging

load_dotenv()

# --- Data Path ---
# All persistent data files (databases, json state) will be stored here.
# This is crucial for data to survive Docker container restarts.
DATA_DIR = "data"
# This line ensures the 'data' directory exists when the bot starts.
os.makedirs(DATA_DIR, exist_ok=True)

# --- Bot Configuration ---
BOT_TOKEN = os.getenv('DISCORD_TOKEN')
COMMAND_PREFIX = ",,"
RECONNECT_DELAY = 5
MAX_RECONNECT_ATTEMPTS = 3
STOP_REACTION = '⏹️'
VOTE_UP_REACTION = '👍'
VOTE_DOWN_REACTION = '👎'
METADATA_FETCH_INTERVAL = 30
# --- Updated file paths to use the data directory ---
STATE_FILE = os.path.join(DATA_DIR, 'state.json')
PREFIXES_FILE = os.path.join(DATA_DIR, 'prefixes.json')

# --- Confessions Configuration ---
CONFESSIONS_DB_FILE = os.path.join(DATA_DIR, 'confessions.db')

# --- Reminders Configuration ---
REMINDERS_DB_FILE = os.path.join(DATA_DIR, 'reminders.db')
REMINDER_CHECK_INTERVAL = 20.0

# --- AI Assistant Configuration ---
AI_PROVIDER = os.getenv('AI_PROVIDER', 'gemini').lower() # Default to gemini if not set
# Gemini settings
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')
GEMINI_MODEL = os.getenv('GEMINI_MODEL', 'models/gemini-1.5-flash-latest')
# DeepSeek settings
DEEPSEEK_API_KEY = os.getenv('DEEPSEEK_API_KEY')
DEEPSEEK_MODEL = os.getenv('DEEPSEEK_MODEL', 'deepseek-chat')
DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
# Local/LM Studio settings
LOCAL_AI_BASE_URL = os.getenv('LOCAL_AI_BASE_URL', 'http://localhost:1234/v1')
LOCAL_AI_MODEL = os.getenv('LOCAL_AI_MODEL', 'local-model')

# --- Bot owner ---
# Hard-coded by the owner's explicit preference: owner mode is a literal, not an
# env lookup. bot.is_owner() is kept as a secondary OR so a future deploy can
# never lock him out.
BOT_OWNER_ID = 278205208797118464

# --- Radio Station Configuration ---
POCKETBASE_URL = os.getenv('POCKETBASE_URL')
# Comma-separated endpoint candidates, tried in order, first healthy wins
# (e.g. "http://host.docker.internal:8090,http://192.168.1.3:8090,https://pb.example.com")
POCKETBASE_URLS = os.getenv('POCKETBASE_URLS', '')
STATIONS_FILE = os.path.join(os.path.dirname(__file__), 'stations.json')

# --- Logging ---
LOG_LEVEL = getattr(logging, os.getenv('LOG_LEVEL', 'INFO').upper(), logging.INFO)

# --- Intents ---
INTENTS = discord.Intents.all()


# --- Permissions ---
PERMISSIONS = discord.Permissions()
PERMISSIONS.read_messages = True
PERMISSIONS.send_messages = True
PERMISSIONS.embed_links = True
PERMISSIONS.read_message_history = True
PERMISSIONS.manage_messages = True
PERMISSIONS.add_reactions = True
PERMISSIONS.use_external_emojis = True
PERMISSIONS.connect = True
PERMISSIONS.speak = True
PERMISSIONS.manage_expressions = True
PERMISSIONS.use_application_commands = True

# --- Other Constants ---
DEFAULT_EMBED_COLOR = discord.Color.blue()