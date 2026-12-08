FROM openjdk:8-jre
WORKDIR /app
ENV JAVA_OPTS="-XX:MaxPermSize=256m -XX:+UseConcMarkSweepGC -XX:+PrintGCDateStamps"
COPY shop-web/target/shop-web-1.0.0.jar app.jar
ENTRYPOINT ["sh", "-c", "java $JAVA_OPTS -jar app.jar"]
