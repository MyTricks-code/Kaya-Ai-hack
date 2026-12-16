run this to setup test server

```
mkdir -p test && cd test && curl -fsSL -o docker-compose.yaml https://github.com/aws-containers/retail-store-sample-app/releases/download/v1.6.3/docker-compose.yaml && printf 'DB_PASSWORD=RetailStorePass123!\n' > .env && docker compose --env-file .env -f docker-compose.yaml down -v && docker compose --env-file .env -f docker-compose.yaml pull && (docker compose --env-file .env -f docker-compose.yaml up -d --wait || docker compose --env-file .env -f docker-compose.yaml up -d --wait) && docker compose --env-file .env -f docker-compose.yaml ps && curl -I -s http://localhost:8888 | head -n 5
```