import yt_dlp
import os
import json

def download_media(url):
    os.makedirs("downloads", exist_ok=True)

    options = {
      "format": "best[height<=1080]/best",
      "outtmpl": "downloads/%(title)s.%(ext)s",
      "noplaylist": True,
      "quiet": False,
      "js_runtimes": {
          "deno": {}
      },
      "remote_components": ["ejs:github"],
}

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            # 1. Fetch info only (no download)
            info = ydl.extract_info(url, download=False)

            # 2. Save info as JSON
            safe_info = ydl.sanitize_info(info)
            json_path = os.path.join("downloads", f"{safe_info.get('id', 'info')}.json")
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(safe_info, f, indent=2, ensure_ascii=False)
            print(f"Info saved to: {json_path}")

            # 3. Download using the already-fetched info
            ydl.process_ie_result(info, download=True)
            print(f"Downloaded: {info.get('title')}")

            return True

    except Exception as e:
        print(f"Download failed: {e}")
        return False


if __name__ == "__main__":
    url = input("Enter video URL: ").strip()
    download_media(url)