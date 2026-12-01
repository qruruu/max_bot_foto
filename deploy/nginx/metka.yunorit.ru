# Metka and Metka Signal. Renewal uses the HTTP challenge route below.
server {
    listen 80;
    listen [::]:80;
    server_name metka.yunorit.ru metka-signal.yunorit.ru;
    location ^~ /.well-known/acme-challenge/ {
        root /var/lib/letsencrypt;
        default_type text/plain;
        try_files $uri =404;
    }
    location / { return 308 https://$host$request_uri; }
}
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name metka.yunorit.ru;
    client_max_body_size 376m;
    ssl_certificate /etc/letsencrypt/live/metka.yunorit.ru/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/metka.yunorit.ru/privkey.pem;
    include /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;
    add_header Strict-Transport-Security "max-age=31536000" always;

    location / {
        proxy_pass http://127.0.0.1:8081;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 180s;
        proxy_send_timeout 180s;
    }
}
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name metka-signal.yunorit.ru;
    client_max_body_size 251m;
    ssl_certificate /etc/letsencrypt/live/metka.yunorit.ru/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/metka.yunorit.ru/privkey.pem;
    include /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;
    add_header Strict-Transport-Security "max-age=31536000" always;

    location / {
        proxy_pass http://127.0.0.1:8082;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 180s;
        proxy_send_timeout 180s;
    }
}
