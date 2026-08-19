#!/bin/bash -x

################################################################################
# 01/01/2024  Roman Ermolaev Original code.                                    #
################################################################################

docker logs telegram_bot >> telegram_bot.log
docker-compose down; docker-compose up -d; sleep 3; watch docker logs telegram_bot
