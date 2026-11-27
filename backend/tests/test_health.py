def test_health_reports_real_postgres_and_redis(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "redis": "ok"}


def test_redis_is_a_real_server_that_tests_can_use(redis_client):
    redis_client.set("greeting", "hello", ex=60)
    assert redis_client.get("greeting") == "hello"
    assert 0 < redis_client.ttl("greeting") <= 60
