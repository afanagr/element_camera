.PHONY: help env up down logs ps test rtsp-stub stub-down

help:
	@echo "make up         — собрать и запустить (http://localhost:8080)"
	@echo "make down       — остановить"
	@echo "make logs       — логи приложения"
	@echo "make test       — pytest"
	@echo "make rtsp-stub  — тестовый RTSP-поток (MediaMTX + ffmpeg) на :8554/test"
	@echo "make stub-down  — остановить тестовый источник"

env:
	@test -f .env || (cp .env.example .env && echo "Создан .env — задайте ADMIN_PASSWORD")

up: env
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100 app

ps:
	docker compose ps

test:
	python3 -m pytest -q

# Тестовый источник: MediaMTX принимает публикацию, ffmpeg её отдаёт.
# В админке добавьте rtsp://host.docker.internal:8554/test
rtsp-stub:
	docker run --rm -d --name rtsp-stub -p 8554:8554 bluenviron/mediamtx:1.21.4
	@sleep 2
	ffmpeg -hide_banner -loglevel warning -re -f lavfi -i testsrc2=size=1280x720:rate=15 -c:v libx264 -preset veryfast -tune zerolatency -g 30 -pix_fmt yuv420p -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:8554/test

stub-down:
	-docker rm -f rtsp-stub
