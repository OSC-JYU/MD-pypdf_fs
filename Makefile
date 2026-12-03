IMAGES := $(shell docker images -f "dangling=true" -q)
CONTAINERS := $(shell docker ps -a -q -f status=exited)
VERSION := 0.2
REPOSITORY := localhost
IMAGE := md-pdf-splitter_fs

ifneq (,$(wildcard .env))
    include .env
    export
endif

.PHONY: check-md-path print-env clean build start stop restart bash

check-md-path:
ifeq ($(MD_PATH),)
	$(error MD_PATH is not set. Please set it in .env file or environment)
endif

print-env:
	@echo "MD_PATH: $(MD_PATH)"

clean:
	docker rm -f $(CONTAINERS)
	docker rmi -f $(IMAGES)

build:
	docker build -t $(REPOSITORY)/messydesk/$(IMAGE):$(VERSION) .

start: check-md-path
	docker run -d --name $(IMAGE) \
		-p 9002:9002 \
		--replace \
		-e MD_URL=http://host.containers.internal:8200 \
		-v $(MD_PATH)/data/:/app/data:Z \
		-e CONTAINER=true \
		-e MD_PATH=/app \
		--restart unless-stopped \
		$(REPOSITORY)/messydesk/$(IMAGE):$(VERSION)

stop:
	docker stop $(IMAGE)
	docker rm $(IMAGE)

restart:
	docker stop $(IMAGE)
	docker rm $(IMAGE)
	$(MAKE) start

bash:
	docker exec -it $(IMAGE) bash

