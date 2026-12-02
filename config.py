import os
from dotenv import load_dotenv

load_dotenv()

__version__ = "1.3.1"

TOKEN = os.getenv("KIRBO_TOKEN")        
GUILD_ID = int(os.getenv("GUILD_ID", 0))    
FFMPEG_PATH = os.getenv("FFMPEG_PATH")    
LLM_CHANNEL_ID = int(os.getenv("LLM_CHANNEL_ID", 0))    
GENERAL_CHAT_CHANNEL_ID = os.getenv("GENERAL_CHAT_CHANNEL_ID")   
COD_VOICE_CHANNEL_ID = os.getenv("COD_VOICE_CHANNEL_ID")      

DISCONNECT_TIMEOUT = 1800

# Set both IDs in .env to enable the automatic voice-join sound.
JOIN_SOUNDBOARD_USER_ID = int(os.getenv("JOIN_SOUNDBOARD_USER_ID") or 0)
JOIN_SOUNDBOARD_SOUND_ID = int(os.getenv("JOIN_SOUNDBOARD_SOUND_ID") or 0)

if not TOKEN or GUILD_ID == 0 or not FFMPEG_PATH:
    raise RuntimeError("Missing env vars in .env ─ see .env.example")


SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET")
SPOTIFY_REDIRECT_URI = os.getenv("SPOTIFY_REDIRECT_URI")
if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
    raise RuntimeError("Missing Spotify credentials")


# Curseforge Stuff
FILES_URL = "https://www.curseforge.com/minecraft/modpacks/team-rocket/files"
CURSEFORGE_CHANNEL_ID = 530799669597700147
CFWIDGET_URL = "https://api.cfwidget.com/minecraft/modpacks/team-rocket"


TROLL_USER_ID = 580546359610966037
TROLL_TEXT_CHANNEL_ID = 530799669597700147
TROLL_YOUTUBE_URL = "https://www.youtube.com/watch?v=UFQkmCDa93o&list=RDUFQkmCDa93o&start_radio=1"


# Amongus
SOUNDBOARD_SOUND_ID = 1479701681095708692
SOUNDBOARD_SOURCE_GUILD_ID = 530799668741799951
AMONGUS_TRIGGER_COOLDOWN = 15
