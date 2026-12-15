FROM mongo:7
COPY mongo-start /usr/local/bin/mongo-start
COPY mongo-app.js /docker-entrypoint-initdb.d/01-pms.js
COPY mongo-ready.js /usr/local/share/mongo-ready.js
