from fastapi import FastAPI
from pydantic import BaseModel
from typing import Dict, List, Union, Optional
import json

from fastapi.concurrency import run_in_threadpool
from openai_service import generate_playlist, generate_entrance_song
from spotify_service import create_playlist, find_entrance_track

app = FastAPI(title="AI Playlist Service")

class PlaylistRequest(BaseModel):
    answers: Dict[str, Union[str, List[str]]]
    user_type: str


# ---------------------------------------------------------------------------
# NEW: Meal Entrance Song Generator (single free song, no user_type/tier).
# Added additively below the existing playlist code — nothing above this
# point, and nothing in the existing /generate-playlist route, is modified.
# ---------------------------------------------------------------------------

class PreviousSong(BaseModel):
    artist: str
    song: str

class EntranceSongRequest(BaseModel):
    answers: Dict[str, Union[str, List[str]]]
    previous_song: Optional[PreviousSong] = None            # kept for backward compatibility
    previous_songs: Optional[List[PreviousSong]] = None      # NEW: full history, prevents cycling back

def calculate_vibe_archetype(answers: dict) -> dict:
    # 1. Base Scores
    scores = {"E": 50, "M": 50, "G": 50, "L": 50, "N": 50}

    def add(d):
        for k, v in d.items():
            scores[k] += v

    # Q1: Event context
    q1 = answers.get("q1", "")
    if "Wedding (Evening" in q1: add({"E": 15, "N": 10})
    elif "Wedding (Drinks" in q1: add({"E": -20, "L": 15})
    elif "Corporate" in q1: add({"M": 10, "G": 10})

    # Q2: Energy (Updated per Spec V2.1)
    q2 = answers.get("q2", "")
    if "High-energy" in q2: add({"E": 25, "G": 5})
    elif "Medium" in q2 or "Elegant" in q2: add({"E": 15})
    elif "Low" in q2: add({"E": 5, "G": -2})

    # Q7: Decades (Era Bias)
    selected_decades = answers.get("q7", [])
    decade_map = {"70s": 20, "80s": 20, "90s": 15, "00s": 10}
    for d in selected_decades:
        for key, score in decade_map.items():
            if key in d: add({"N": score})

    # Q8: Genre Pick (DOMINANT DRIVER per Spec V2.1)
    primary_genre = "GENERAL"
    genres = answers.get("q8", [])
    for g in genres:
        if "Indie" in g:
            add({"G": -30, "N": 10, "E": 5})
            primary_genre = "INDIE_ALT"
        elif "House" in g:
            add({"G": 30, "E": 10, "M": 10})
            primary_genre = "HOUSE_DANCE"
        elif "Disco" in g or "Funk" in g:
            add({"G": -10, "N": 20, "E": 5})
            primary_genre = "DISCO_FUNK"
        elif "Pop" in g or "Chart" in g:
            add({"M": 20, "G": 5, "E": 5})
            primary_genre = "POP_CHART"

    # Clip scores 0-100
    for k in scores:
        scores[k] = max(0, min(100, scores[k]))

    E, M, G, L, N = scores.values()

    # 2. Archetype Selection (Thresholds)
    archetype = "CUSTOM"
    if G >= 65 and E >= 60: archetype = "IBIZA_AFTERGLOW"
    elif E <= 40 and L >= 55: archetype = "CHAMPAGNE_SUNSET"
    elif N >= 65 and E >= 45: archetype = "GOLDEN_NOSTALGIA"
    elif M >= 65 and E >= 50: archetype = "MODERN_LUXE"
    elif G <= 35 and N >= 40: archetype = "INDIE_DISCO"
    
    # 3. Create the Vibe Fingerprint (DNA for OpenAI)
    fingerprint = {
        "archetype": archetype,
        "primary_genre": primary_genre,
        "energy_level": "HIGH" if E > 70 else "MEDIUM" if E > 40 else "LOW",
        "era_bias": selected_decades,
        "genre_constraints": {
            "target_percent": 75 if primary_genre != "GENERAL" else 40,
            "prohibited_drift": "EDM/House" if primary_genre == "INDIE_ALT" else "Indie"
        }
    }

    return fingerprint

@app.post("/generate-playlist")
async def generate_playlist_api(payload: PlaylistRequest):
    target_count = 15 if payload.user_type.lower() == "free" else 50
    
    # Calculate Fingerprint instead of just a label
    fingerprint = calculate_vibe_archetype(payload.answers)

    # Merge Q10 + Q11 Banned Artists
    banned = []
    q10 = payload.answers.get("q10", "")
    if isinstance(q10, str) and q10.strip(): banned.append(q10.strip())
    q11 = payload.answers.get("q11", [])
    if isinstance(q11, list): banned.extend([str(x).strip() for x in q11 if x])

    # AI Generation with Fingerprint
    ai_json = await run_in_threadpool(
        generate_playlist,
        {
            "fingerprint": fingerprint,
            "do_not_play": ", ".join(banned),
            "num_songs": 25 if payload.user_type.lower() == "free" else 65,
        }
    )

    try:
        data = json.loads(ai_json)
    except Exception:
        return {"success": False, "error": "AI Response Error"}

    # Spotify Creation
    result = await run_in_threadpool(
        create_playlist,
        data["title"],
        data["description"],
        data["tracks"],
        banned,
        target_count,
    )

    return {
        "success": True,
        "playlist": {
            "title": data["title"],
            "description": data["description"],
            "vibe_archetype": fingerprint["archetype"],
            "spotify_url": result["url"],
            "tracks": [{"artist": t["spotify"]["artist"], "song": t["spotify"]["song"]} for t in result["verified_tracks"]]
        }
    }

@app.get("/")
def health(): return {"status": "ok"}


# ---------------------------------------------------------------------------
# NEW: Meal Entrance Song Generator logic + route.
# Per spec (Soundtrack My Night — Meal Entrance Quiz Spec):
#   - 5 questions (+ optional Q6 Do Not Play) -> E/M/G/N/C scores
#   - Q3 is the dominant/locked genre signal
#   - Output is exactly ONE validated song, never a list
#   - Do Not Play artists are a hard exclusion (checked after AI generation)
#   - "Generate another" reuses the same answers + excludes the previous song
# ---------------------------------------------------------------------------

# Prohibited genre drift per primary genre lane (mirrors the existing
# playlist genre_constraints pattern in calculate_vibe_archetype).
ENTRANCE_GENRE_PROHIBITED_DRIFT = {
    "HOUSE_DANCE": "Indie/Rock/Acoustic",
    "INDIE_ALT": "House/EDM",
    "ROCK_CLASSIC": "House/EDM",
    "DISCO_FUNK": "House/EDM",
    "POP": "Heavy Rock/Metal",
    "THROWBACK": "Modern EDM/Trap",
    "GENERAL": "none",
}

def _bucket5(score: int) -> str:
    """5-level bucket used for nostalgia/crowd_interaction, matching the
    wording used in the spec's example fingerprint (LOW..VERY_HIGH)."""
    if score >= 80: return "VERY_HIGH"
    if score >= 60: return "HIGH"
    if score >= 45: return "MEDIUM_HIGH"
    if score >= 25: return "MEDIUM"
    return "LOW"

def calculate_entrance_fingerprint(answers: dict) -> dict:
    scores = {"E": 50, "M": 50, "G": 50, "N": 50, "C": 50}

    def add(d):
        for k, v in d.items():
            scores[k] += v

    # Q1: Desired room reaction
    q1 = answers.get("q1", "")
    if "Smile" in q1: add({"E": 5, "C": 10})
    elif "Sing along" in q1: add({"E": 15, "N": 15, "C": 25})
    elif "wild" in q1: add({"E": 30, "C": 30, "G": 5})
    elif "festival" in q1.lower(): add({"E": 30, "G": 25, "M": 10, "C": 20})
    elif "cool song choice" in q1.lower(): add({"E": 5, "M": 10, "C": -5})

    # Q2: Entrance style
    q2 = answers.get("q2", "")
    if "hands-in-the-air" in q2.lower() or "Big hands" in q2: add({"E": 25, "G": 15, "C": 20})
    elif "Classic singalong" in q2: add({"N": 25, "E": 15, "C": 25})
    elif "playful" in q2.lower(): add({"E": 15, "C": 20, "M": 5})
    elif "stylish and unexpected" in q2: add({"M": 15, "E": -5, "C": -10})
    elif "Festival" in q2 or "Ibiza" in q2: add({"E": 30, "G": 30, "M": 10})

    # Q3: Musical lane -- DOMINANT genre signal, must not be overridden by energy
    q3 = answers.get("q3", "")
    primary_genre = "GENERAL"
    if "Pop" in q3:
        add({"G": -5, "M": 10, "E": 10}); primary_genre = "POP"
    elif "90s" in q3 or "00s" in q3 or "throwback" in q3.lower():
        add({"N": 30, "E": 10, "C": 10}); primary_genre = "THROWBACK"
    elif "House" in q3 or "Ibiza" in q3:
        add({"G": 35, "E": 20, "M": 10}); primary_genre = "HOUSE_DANCE"
    elif "Indie" in q3 or "alternative" in q3.lower():
        add({"G": -30, "N": 10, "E": 10}); primary_genre = "INDIE_ALT"
    elif "Rock" in q3:
        add({"G": -25, "N": 20, "C": 15}); primary_genre = "ROCK_CLASSIC"
    elif "Disco" in q3 or "funky" in q3.lower() or "Funk" in q3:
        add({"G": -10, "N": 25, "E": 10}); primary_genre = "DISCO_FUNK"

    # Q4: Reference/taste track (style signal only, not the final answer)
    q4 = answers.get("q4", "")
    reference_track = ""
    if "Gimme" in q4:
        add({"N": 25, "E": 15, "C": 20}); reference_track = "ABBA - Gimme! Gimme! Gimme!"
    elif "Brightside" in q4:
        add({"G": -25, "N": 15, "E": 20, "C": 25}); reference_track = "The Killers - Mr. Brightside"
    elif "Feel So Close" in q4:
        add({"G": 30, "E": 25, "M": 5}); reference_track = "Calvin Harris - Feel So Close"
    elif "Levels" in q4:
        add({"G": 30, "E": 30, "N": 10, "C": 20}); reference_track = "Avicii - Levels"
    elif "Don't Stop Me Now" in q4:
        add({"G": -20, "N": 30, "E": 25, "C": 30}); reference_track = "Queen - Don't Stop Me Now"
    elif "Levitating" in q4:
        add({"M": 25, "E": 15}); reference_track = "Dua Lipa - Levitating"

    # Q5: Familiarity vs discovery
    q5 = answers.get("q5", "")
    discovery_mode = False
    familiarity = "FAMILIAR"
    if "crowd-pleaser" in q5.lower():
        add({"N": 15, "C": 30}); familiarity = "CROWD_PLEASER"
    elif "not completely obvious" in q5.lower():
        add({"C": 15, "M": 5}); familiarity = "FAMILIAR"
    elif "personal to us" in q5.lower():
        familiarity = "PERSONAL"
    elif "not expect" in q5.lower():
        add({"M": 15, "C": -15}); familiarity = "UNEXPECTED"
    elif "wildcard" in q5.lower():
        add({"M": 10}); familiarity = "WILDCARD"; discovery_mode = True

    # Clip scores 0-100
    for k in scores:
        scores[k] = max(0, min(100, scores[k]))

    E, M, G, N, C = scores["E"], scores["M"], scores["G"], scores["N"], scores["C"]

    fingerprint = {
        "occasion": "MEAL_ENTRANCE",
        "primary_genre": primary_genre,
        "energy": "HIGH" if E > 70 else "MEDIUM" if E > 40 else "LOW",
        "crowd_interaction": _bucket5(C),
        "nostalgia": _bucket5(N),
        "familiarity": familiarity,
        "discovery_mode": discovery_mode,
        "reference_track": reference_track,
        "genre_constraints": {
            "prohibited_drift": ENTRANCE_GENRE_PROHIBITED_DRIFT.get(primary_genre, "none")
        },
    }
    return fingerprint

@app.post("/generate-entrance-song")
async def generate_entrance_song_api(payload: EntranceSongRequest):
    fingerprint = calculate_entrance_fingerprint(payload.answers)

    # Q6: Do Not Play artists (hard exclusion) -- accepts either a list
    # under "q6" or individual "q6_1"/"q6_2"/"q6_3" keys.
    banned = []
    q6 = payload.answers.get("q6", [])
    if isinstance(q6, list):
        banned.extend([str(x).strip() for x in q6 if x])
    elif isinstance(q6, str) and q6.strip():
        banned.append(q6.strip())
    for key in ("q6_1", "q6_2", "q6_3"):
        val = payload.answers.get(key, "")
        if isinstance(val, str) and val.strip():
            banned.append(val.strip())

    # Merge previous_song (legacy, single) + previous_songs (full history) so
    # a song already shown earlier in this session can never come back,
    # instead of only excluding the single most recent one.
    excluded_songs = []
    if payload.previous_song:
        excluded_songs.append(payload.previous_song.dict())
    if payload.previous_songs:
        excluded_songs.extend([s.dict() for s in payload.previous_songs])

    ai_json = await run_in_threadpool(
        generate_entrance_song,
        {
            "fingerprint": fingerprint,
            "do_not_play": ", ".join(banned),
            "previous_song": excluded_songs[-1] if excluded_songs else None,
            "previous_songs": excluded_songs,
        }
    )

    try:
        data = json.loads(ai_json)
        candidates = data.get("candidates", [])
    except Exception:
        return {"success": False, "error": "AI Response Error"}

    track = await run_in_threadpool(
        find_entrance_track,
        candidates,
        banned,
        excluded_songs,
    )

    if not track:
        return {"success": False, "error": "No valid entrance song found matching the vibe and exclusions."}

    return {
        "success": True,
        "playlist": {
            "title": "Your Meal Entrance Song",
            "description": track["why"],
            "vibe_archetype": fingerprint["primary_genre"],
            "spotify_url": track["spotify_url"],
            "tracks": [
                { "artist": track["artist"], "song": track["song"] }
            ]
        }
    }