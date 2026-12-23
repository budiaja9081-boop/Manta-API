MANTA API - REST API gratis tanpa API key
Pasang di Ubuntu (Termux):  apt update && apt install -y python3 unzip
Jalankan:                   unzip MantaApi.zip && cd MantaApi && python3 server.py
Buka:                       http://localhost:8080
Publik (di Termux biasa):   cloudflared tunnel --url http://localhost:8080
Hanya butuh Python 3, tanpa pip.
