#!/bin/bash -x

################################################################################
# 23/09/2026  Roman Ermolaev Original code.                                    #
################################################################################

# 1. Авторизуйся в Docker Hub (если еще не авторизован)
docker login

# 2. Собери образ с правильным тегом твоего репозитория
docker build -t dinky98/mindlogicbot:latest .
# docker build -t dinky98/mindlogicbot:6.0 -t dinky98/mindlogicbot:latest .

# 3. Отправь (push) образ в репозиторий
docker push dinky98/mindlogicbot:latest
