# ytdownload (FastAPI + yt-dlp)

## Setup

1. Install FFmpeg
   - Ubuntu/Debian: `sudo apt install ffmpeg`
   - macOS: `brew install ffmpeg`
   - Windows: `winget install ffmpeg`
2. Install a JavaScript runtime (Deno is recommended). Recent yt-dlp versions need
   one to read YouTube. See https://github.com/yt-dlp/yt-dlp/wiki/EJS
3. Install Python packages:

       python -m venv venv
       source venv/bin/activate        # Windows: venv\Scripts\activate
       pip install -r requirements.txt

4. Run:

       uvicorn main:app --host 0.0.0.0 --port 8000

5. Open http://localhost:8000

## Keep it working

YouTube changes often. Update yt-dlp regularly (a weekly cron job is enough):

    pip install -U yt-dlp

## Configuration (environment variables)

| Variable          | Default | Meaning                                      |
|-------------------|---------|----------------------------------------------|
| MAX_DURATION      | 3600    | Longest video allowed, in seconds            |
| MAX_CONCURRENT    | 2       | Downloads processed at the same time         |
| RATE_LIMIT        | 10      | Requests allowed per IP per window           |
| RATE_WINDOW       | 60      | Window length, in seconds                    |
| YTDLP_COOKIES     | unset   | Path to a cookies.txt, if YouTube blocks your server IP |
| YTDLP_COOKIES_CONTENT | unset | Netscape-format cookie file contents |
| YTDLP_COOKIES_BASE64 | unset | Base64-encoded Netscape cookie file contents |

## Deploying

### Render

1. Push this project to GitHub.
2. In Render, choose **New > Blueprint** and select the repository.
3. Render will use `render.yaml` and build the Docker image.
4. Once deployed, open the generated `*.onrender.com` URL.

The Docker image includes Python, FFmpeg, and Node.js. `YTDLP_COOKIES` can be
added as a Render secret environment variable if YouTube requires a
cookies.txt file.

- Use a VPS, not a serverless platform.
- Put Nginx or Caddy in front for HTTPS, and run uvicorn with `--proxy-headers`
  so rate limiting sees real client IPs.
- Raise the proxy's read timeout (e.g. 300 s). The file is prepared before it is sent.
