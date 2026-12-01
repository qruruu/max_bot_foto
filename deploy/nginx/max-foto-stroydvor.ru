# Keep the existing MAX webhook; move browser traffic to Metka.
server {
    listen 80;
    listen [::]:80;
    server_name max-foto-stroydvor.ru;
    location ^~ /.well-known/acme-challenge/ {
        root /var/lib/letsencrypt;
        try_files $uri =404;
    }
    location / { return 308 https://metka.yunorit.ru$request_uri; }
}
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name max-foto-stroydvor.ru;
    client_max_body_size 376m;
    ssl_certificate /etc/letsencrypt/live/max-foto-stroydvor.ru/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/max-foto-stroydvor.ru/privkey.pem;
    include /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;
    location = /api/webhooks/max {
        proxy_pass http://127.0.0.1:8081;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
        proxy_send_timeout 120s;
    }
    location / { return 308 https://metka.yunorit.ru$request_uri; }
}
