server {
    listen 80;
    listen [::]:80;
    server_name yunorit.ru;
    location ^~ /.well-known/acme-challenge/ {
        root /var/lib/letsencrypt;
        default_type text/plain;
        try_files $uri =404;
    }
    location / { return 308 https://yunorit.ru$request_uri; }
}

server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    server_name yunorit.ru;
    ssl_certificate /etc/letsencrypt/live/yunorit.ru/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/yunorit.ru/privkey.pem;
    include /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header X-Content-Type-Options nosniff always;

    root /opt/yunorit-site/dist;
    index index.html;

    gzip on;
    gzip_types text/css application/javascript application/xml image/svg+xml;

    location = /api/contact {
        client_max_body_size 16k;
        proxy_pass http://127.0.0.1:8766;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
    }
    location ~ /\. { return 404; }
    location / { try_files $uri $uri/ =404; }
}
