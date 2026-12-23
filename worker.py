"""
VidP - pod LangIdent
Détecte la langue parlée dans une vidéo avec faster-whisper (modèle "tiny", CPU).

Deux façons de l'utiliser :
  1) Test local, sans Redis ni Kubernetes :
       python worker.py --file ma_video.mp4
  2) Mode pod (défaut) : attend des tâches dans la file Redis IN_QUEUE,
     écrit /data/jobs/<id>/lang.json puis passe la tâche à OUT_QUEUE.

Format d'une tâche (JSON) : {"id": "t1", "video": "/data/input/test.mp4", ...}
"""
import argparse
import json
import os
import shutil
import subprocess
import time

import numpy as np
from faster_whisper import WhisperModel, decode_audio

from langues import nom_langue

# "tiny" se trompe souvent sur les langues autres que l'anglais : "base" est
# bien plus fiable pour un coût modéré (on ne fait que détecter la langue).
MODEL_NAME = os.getenv("WHISPER_MODEL", "base")
MODEL_DIR = os.getenv("MODEL_DIR", "models")  # /models dans Docker
AUDIO_SECONDS = int(os.getenv("AUDIO_SECONDS", "900"))  # durée max d'audio chargée
N_WINDOWS = int(os.getenv("N_WINDOWS", "5"))  # nb d'extraits de 30 s analysés
# En dessous de ce score, on ne prétend pas connaître la langue (ex. une
# chanson sur de la musique, où Whisper devine presque au hasard).
MIN_PROB = float(os.getenv("MIN_PROB", "0.6"))
DATA_DIR = os.getenv("DATA_DIR", "/data")

print(f"[langident] chargement du modèle {MODEL_NAME}...", flush=True)
model = WhisperModel(
    MODEL_NAME,
    device="cpu",
    compute_type="int8",       # plus rapide et moins gourmand en énergie
    cpu_threads=int(os.getenv("CPU_THREADS", "2")),
    download_root=MODEL_DIR,
)


SAMPLE_RATE = 16000  # format attendu par Whisper : 16 kHz mono


def load_audio(video_path: str):
    """Renvoie le début de la piste audio (numpy float32, 16 kHz mono),
    ou None si la vidéo n'a pas de son.
    Utilise ffmpeg s'il est installé (le plus rapide), sinon le décodeur
    PyAV fourni avec faster-whisper (aucune installation en plus, marche
    aussi sous Windows)."""
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"vidéo introuvable : {video_path}")

    if shutil.which("ffmpeg"):
        cmd = ["ffmpeg", "-loglevel", "error", "-i", video_path,
               "-t", str(AUDIO_SECONDS), "-vn", "-ac", "1",
               "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
        res = subprocess.run(cmd, capture_output=True)
        if res.returncode != 0 or len(res.stdout) < 2000:
            return None
        return np.frombuffer(res.stdout, np.int16).astype(np.float32) / 32768.0

    try:
        audio = decode_audio(video_path, sampling_rate=SAMPLE_RATE)
    except Exception:  # pas de piste audio, ou fichier illisible
        return None
    audio = audio[: AUDIO_SECONDS * SAMPLE_RATE]
    return audio if audio.size > 1000 else None


WINDOW = 30 * SAMPLE_RATE  # Whisper analyse des fenêtres de 30 s


def detect_language(video_path: str) -> dict:
    """Analyse N_WINDOWS extraits de 30 s répartis sur toute la vidéo (pas
    seulement le début, qui contient souvent un générique ou de la musique),
    puis fait la moyenne des probabilités de chaque langue."""
    start = time.time()
    audio = load_audio(video_path)
    if audio is None:
        return {"lang": None, "langue": "aucune (pas de son)", "lang_prob": 0.0,
                "reason": "pas de piste audio",
                "seconds": round(time.time() - start, 2)}

    if len(audio) <= WINDOW:
        starts = [0]
    else:
        starts = sorted(set(np.linspace(0, len(audio) - WINDOW, N_WINDOWS).astype(int)))

    scores, used = {}, 0
    for s in starts:
        chunk = audio[s:s + WINDOW]
        try:
            # vad_filter : ne garde que la parole (enlève musique et silences)
            _, _, probs = model.detect_language(audio=chunk, vad_filter=True)
        except Exception:
            continue  # extrait sans aucune parole : on l'ignore
        used += 1
        for lang, p in probs:
            scores[lang] = scores.get(lang, 0.0) + p

    if not used:
        return {"lang": None, "langue": "aucune (pas de parole)", "lang_prob": 0.0,
                "reason": "aucune parole détectée",
                "seconds": round(time.time() - start, 2)}

    top = sorted(((l, v / used) for l, v in scores.items()),
                 key=lambda x: x[1], reverse=True)[:3]
    best, best_p = top[0][0], float(top[0][1])
    confident = best_p >= MIN_PROB
    return {
        "lang": best if confident else None,   # code pour Subtitle (None = incertain)
        "langue": nom_langue(best) if confident else "incertaine",
        "guess": best,                         # meilleure hypothèse, même incertaine
        "hypothese": nom_langue(best),
        "confident": confident,
        "lang_prob": round(best_p, 3),
        "top3": {nom_langue(l): round(float(p), 3) for l, p in top},
        "windows_used": used,
        "seconds": round(time.time() - start, 2),
    }


def handle_job(job: dict) -> dict:
    result = detect_language(job["video"])
    out_dir = os.path.join(DATA_DIR, "jobs", str(job["id"]))
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "lang.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)  # garde les accents
    job["langue"] = result.get("langue")  # nom en français, pour la page web
    job["lang"] = result["lang"]          # transmis à Subtitle, qui n'aura
    job["lang_prob"] = result["lang_prob"]  # pas à redétecter la langue
    return job


def run_worker():
    import redis
    r = redis.Redis(host=os.getenv("REDIS_HOST", "redis"),
                    port=int(os.getenv("REDIS_PORT", "6379")))
    in_q = os.getenv("IN_QUEUE", "langident")
    out_q = os.getenv("OUT_QUEUE", "subtitle")
    print(f"[langident] prêt, j'écoute la file '{in_q}'", flush=True)

    while True:
        _, raw = r.brpop(in_q)  # bloque sans consommer de CPU tant que la file est vide
        job = json.loads(raw)
        try:
            job = handle_job(job)
            r.lpush(out_q, json.dumps(job))
            print(f"[langident] {job['id']}: {job['lang']} "
                  f"({job['lang_prob']:.0%})", flush=True)
        except Exception as e:  # une vidéo cassée ne doit pas tuer le pod
            job["error"] = f"langident: {e}"
            r.lpush("errors", json.dumps(job))
            print(f"[langident] ERREUR {job.get('id')}: {e}", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--file", help="tester sur une vidéo locale, sans Redis")
    args = p.parse_args()
    if args.file:
        print(json.dumps(detect_language(args.file), indent=2, ensure_ascii=False))
    else:
        run_worker()
