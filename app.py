# --- WordPress async upload support -----------------------------------------
from requests.auth import HTTPBasicAuth
import mimetypes

WP_STATUS_FILENAME = "wp_status.json"

def wp_load_status():
    try:
        with open(WP_STATUS_FILENAME, 'r') as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}

def wp_save_status(job_id, attachment_id, source_url):
    statuses = wp_load_status()
    statuses[job_id] = {"attachment_id": attachment_id, "source_url": source_url}
    with open(WP_STATUS_FILENAME, 'w') as f:
        json.dump(statuses, f)
        f.flush()
        os.fsync(f.fileno())

def _wp_api_base():
    base = os.environ.get("WP_API_BASE")  # e.g. https://mtdcnc.com/wp-json/wp/v2
    if not base:
        raise RuntimeError("Missing env var WP_API_BASE")
    return base.rstrip('/')

def _wp_auth():
    user = os.environ.get("WP_USER")
    app_pass = os.environ.get("WP_APP_PASSWORD")
    if not user or not app_pass:
        raise RuntimeError("Missing WP_USER or WP_APP_PASSWORD")
    return HTTPBasicAuth(user, app_pass)

def async_upload_to_wordpress(job_id, video_url, filename, title, alt_text, post_id):
    try:
        # 1) Download Bunny file to disk (streamed)
        temp_file = f'wp_{job_id}'
        app.logger.info(f"[WP {job_id}] Downloading {video_url}")
        with requests.get(video_url, stream=True) as r:
            r.raise_for_status()
            with open(temp_file, 'wb') as f:
                for chunk in r.iter_content(1048576):
                    f.write(chunk)
        app.logger.info(f"[WP {job_id}] Download complete")

        # 2) Upload to WP /media (multipart)
        api_base = _wp_api_base()
        media_ep = f"{api_base}/media"
        mime, _ = mimetypes.guess_type(filename or "")
        mime = mime or "video/mp4"
        with open(temp_file, "rb") as fh:
            files = {"file": (filename or f"video_{job_id}.mp4", fh, mime)}
            headers = {"Content-Disposition": f'attachment; filename="{filename or f"video_{job_id}.mp4"}"'}
            resp = requests.post(media_ep, files=files, headers=headers, auth=_wp_auth(), timeout=900)
        resp.raise_for_status()
        media_json = resp.json()
        attachment_id = media_json.get("id")
        source_url = media_json.get("source_url")
        app.logger.info(f"[WP {job_id}] Uploaded: id={attachment_id} url={source_url}")

        # 3) Optional: set meta or attach to post
        if any([title, alt_text, post_id]):
            patch = {}
            if title:   patch["title"] = title
            if alt_text: patch["alt_text"] = alt_text
            if post_id: patch["post"] = int(post_id)
            try:
                u = f"{api_base}/media/{attachment_id}"
                pr = requests.post(u, json=patch, auth=_wp_auth(), timeout=120)
                pr.raise_for_status()
                app.logger.info(f"[WP {job_id}] Metadata updated")
            except Exception as e:
                app.logger.warning(f"[WP {job_id}] Meta update failed: {e}")

        # 4) Cleanup & save status
        try:
            os.remove(temp_file)
        except Exception:
            pass

        wp_save_status(job_id, attachment_id, source_url)

    except Exception as e:
        app.logger.error(f"[WP {job_id}] Upload error: {e}")

@app.route('/upload-to-wordpress', methods=['POST'])
def upload_to_wordpress():
    data = request.json or {}
    video_url = data.get('video_url')
    filename  = data.get('filename')  # e.g. "my-video.mp4"
    title     = data.get('title')     # optional
    alt_text  = data.get('alt_text')  # optional
    post_id   = data.get('post_id')   # optional: attach to a post

    if not video_url:
        return jsonify({'error': 'Missing video_url'}), 400

    job_id = str(uuid.uuid4())
    app.logger.info(f"[WP {job_id}] Received job")
    thread = threading.Thread(
        target=async_upload_to_wordpress,
        args=(job_id, video_url, filename, title, alt_text, post_id),
        daemon=True
    )
    thread.start()
    return jsonify({'status': 'processing', 'job_id': job_id}), 202

@app.route('/wp-status', methods=['GET'])
def wp_status():
    job_id = request.args.get('job_id')
    if not job_id:
        return jsonify({'error': 'Missing job_id parameter'}), 400

    statuses = wp_load_status()
    entry = statuses.get(job_id)
    if entry:
        return jsonify(entry), 200
    return jsonify({'error': 'Not found'}), 404
# --- end WordPress support ---------------------------------------------------
