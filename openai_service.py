import os
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

def generate_playlist(context: dict) -> str:
    f = context["fingerprint"]
    num = context["num_songs"]

    prompt = f"""
You are a world-class DJ and playlist curator.
Return ONLY valid JSON.

TASK:
Invent a UNIQUE, CATCHY, and CREATIVE playlist title and generate exactly {num} tracks.

VIBE FINGERPRINT (STRICT OBEDIENCE REQUIRED):
- Primary Genre: {f['primary_genre']}
- Energy Level: {f['energy_level']}
- Eras/Decades: {', '.join(f['era_bias'])}
- Archetype Category: {f['archetype']}

CONSTRAINTS:
1. TITLE: Do NOT use the word "{f['archetype']}" in the title. Invent something fresh based on the genre and eras.
2. GENRE DOMINANCE: At least {f['genre_constraints']['target_percent']}% of tracks MUST be {f['primary_genre']}.
3. PROHIBITED DRIFT: Strictly avoid {f['genre_constraints']['prohibited_drift']} tracks.
4. DO NOT PLAY: {context['do_not_play']}

JSON FORMAT:
{{
  "title": "Your Invented Creative Title",
  "description": "One sentence describing the vibe",
  "tracks": [
    {{ "artist": "Artist Name", "song": "Song Title" }}
  ]
}}
"""

    r = client.chat.completions.create(
        model="gpt-4o-mini",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": "You are a specialized music curator who follows genre constraints perfectly."},
            {"role": "user", "content": prompt},
        ],
    )
    return r.choices[0].message.content


# ---------------------------------------------------------------------------
# NEW: Meal Entrance Song Generator support. Added additively — does not
# modify generate_playlist() or its prompt above.
# ---------------------------------------------------------------------------

def generate_entrance_song(context: dict) -> str:
    """
    Asks the model for a RANKED LIST of candidate tracks (not just one),
    so the backend can reject banned/duplicate/unverifiable candidates and
    fall back to the next best one without another AI round trip.
    """
    f = context["fingerprint"]
    prev_songs = context.get("previous_songs") or []

    prev_line = ""
    if prev_songs:
        already_shown = "; ".join(f'"{s["song"]}" by {s["artist"]}' for s in prev_songs if s.get("artist") and s.get("song"))
        if already_shown:
            prev_line = f"- Do NOT recommend any of these already-shown songs again: {already_shown}."

    prompt = f"""
You are a wedding DJ expert picking ONE song for a couple's meal/reception entrance.
Return ONLY valid JSON.

TASK:
Rank 6 candidate entrance songs from best to worst fit for this couple.

MEAL ENTRANCE VIBE FINGERPRINT (STRICT OBEDIENCE REQUIRED):
- Primary Genre Lane (DOMINANT, do not override with energy): {f['primary_genre']}
- Energy: {f['energy']} (high energy means high energy WITHIN the genre lane, never automatically House/EDM)
- Crowd Interaction target: {f['crowd_interaction']}
- Nostalgia level: {f['nostalgia']}
- Familiarity preference: {f['familiarity']}
- Reference taste track (style guide only, do NOT just return this track): {f['reference_track']}
- Prohibited genre drift: {f['genre_constraints']['prohibited_drift']}

CONSTRAINTS:
1. Every candidate must fit the Primary Genre Lane above. Do not drift into {f['genre_constraints']['prohibited_drift']}.
2. Respect the familiarity preference: crowd-pleaser = very recognisable, wildcard = more of a deep cut.
3. DO NOT PLAY (hard exclusion, never include these artists): {context['do_not_play'] or 'none'}
{prev_line}
4. Order candidates from strongest fit (index 0) to weakest.
5. For each candidate, give a one-sentence "why" tying it to the couple's actual answers (energy, genre lane, crowd reaction, familiarity).

JSON FORMAT:
{{
  "candidates": [
    {{ "artist": "Artist Name", "song": "Song Title", "why": "One sentence reason." }}
  ]
}}
"""

    r = client.chat.completions.create(
        model="gpt-4o-mini",
        response_format={"type": "json_object"},
        temperature=1.1,
        messages=[
            {"role": "system", "content": "You are a wedding DJ expert who strictly follows genre-lane and exclusion rules."},
            {"role": "user", "content": prompt},
        ],
    )
    return r.choices[0].message.content