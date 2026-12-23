# Pod LangIdent

Détecte la langue parlée dans une vidéo (faster-whisper, modèle `base`, CPU, int8).
Le pod analyse 5 extraits de 30 s répartis sur la vidéo et fait la moyenne des probabilités, pour ne pas être trompé par un générique ou une intro dans une autre langue.

- Entrée : une tâche JSON dans la file Redis `langident`, par ex. `{"id": "t1", "video": "/data/input/test.mp4"}`
- Sortie : `/data/jobs/<id>/lang.json` + la tâche enrichie (`lang`, `lang_prob`) poussée dans la file `subtitle`
- Vidéo sans son : `lang = null`, le pipeline continue
- Erreur : la tâche part dans la file `errors`, le pod continue de tourner

## 1. Test sur votre machine (sans Docker ni Kubernetes)

```bash
pip install -r requirements.txt      # + ffmpeg installé sur la machine
python worker.py --file ma_video.mp4
```

## 2. Test dans Docker

```bash
docker build -t VOTRE_COMPTE/vidp-langident:1.0 .
docker run --rm -v "$PWD":/videos VOTRE_COMPTE/vidp-langident:1.0 \
  python worker.py --file /videos/ma_video.mp4
docker push VOTRE_COMPTE/vidp-langident:1.0
```

## 3. Dans Kubernetes

```bash
kubectl apply -f ../k8s/redis.yaml -f ../k8s/langident.yaml
sudo cp ma_video.mp4 /srv/vidp/input/
kubectl exec deploy/redis -- redis-cli LPUSH langident '{"id":"t1","video":"/data/input/ma_video.mp4"}'
kubectl logs -f deploy/langident
cat /srv/vidp/jobs/t1/lang.json
```

## Réglages (variables d'environnement)

| Variable | Défaut | Rôle |
|---|---|---|
| `WHISPER_MODEL` | `base` | `tiny` plus rapide mais se trompe souvent hors anglais ; `small` encore plus fiable |
| `AUDIO_SECONDS` | `900` | durée max d'audio chargée (15 min) |
| `N_WINDOWS` | `5` | nombre d'extraits de 30 s analysés |
| `CPU_THREADS` | `2` | threads CPU utilisés |
| `IN_QUEUE` / `OUT_QUEUE` | `langident` / `subtitle` | files Redis |
