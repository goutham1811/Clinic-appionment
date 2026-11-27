from sqlalchemy import text

from seed.load import load_seed


def scalar(conn, sql):
    return conn.execute(text(sql)).scalar_one()


def test_seed_loads_two_branches_ten_specialties_and_about_thirty_doctors(seeded_db):
    with seeded_db.connect() as conn:
        assert scalar(conn, "SELECT count(*) FROM branches") == 2
        assert scalar(conn, "SELECT count(*) FROM specialties") == 10
        assert scalar(conn, "SELECT count(*) FROM doctors") == 30
        assert scalar(conn, "SELECT DISTINCT timezone FROM branches") == "Asia/Kolkata"


def test_every_specialty_has_one_or_two_doctors_in_each_branch(seeded_db):
    with seeded_db.connect() as conn:
        counts = conn.execute(
            text(
                "SELECT branch_id, specialty_id, count(*) FROM doctors GROUP BY 1, 2 ORDER BY 1, 2"
            )
        ).all()
    assert len(counts) == 20
    assert {c[2] for c in counts} == {1, 2}


def test_three_shifts_exist_and_each_one_has_doctors(seeded_db):
    with seeded_db.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT s.name, s.start_time::text, s.end_time::text, s.crosses_midnight, "
                "count(d.id) FROM shifts s LEFT JOIN doctors d ON d.shift_id = s.id "
                "GROUP BY s.id ORDER BY s.start_time"
            )
        ).all()
    assert [(r[1], r[2], r[3]) for r in rows] == [
        ("06:00:00", "14:00:00", False),
        ("14:00:00", "22:00:00", False),
        ("22:00:00", "06:00:00", True),
    ]
    assert all(r[4] > 0 for r in rows)
    # Most specialties have no overnight cover.
    assert rows[2][4] < rows[0][4]


def test_doctors_have_weekly_patterns_with_days_off_matching_their_shift(seeded_db):
    with seeded_db.connect() as conn:
        mismatched = scalar(
            conn,
            "SELECT count(*) FROM working_hours w JOIN doctors d ON d.id = w.doctor_id "
            "JOIN shifts s ON s.id = d.shift_id "
            "WHERE w.start_time <> s.start_time OR w.end_time <> s.end_time",
        )
        days_per_doctor = (
            conn.execute(text("SELECT count(*) FROM working_hours GROUP BY doctor_id"))
            .scalars()
            .all()
        )
        no_pattern = scalar(
            conn,
            "SELECT count(*) FROM doctors WHERE id NOT IN (SELECT doctor_id FROM working_hours)",
        )
    assert mismatched == 0
    assert no_pattern == 0
    assert all(1 <= d <= 6 for d in days_per_doctor)  # every doctor has at least one day off


def test_seed_has_services_prices_and_policy_defaults(seeded_db):
    with seeded_db.connect() as conn:
        assert scalar(conn, "SELECT count(*) FROM services") == 10
        assert scalar(conn, "SELECT count(*) FROM doctor_services") == 30
        windows = scalar(conn, "SELECT value FROM policies WHERE key = 'booking_window_days'")
    assert windows == 60


def test_seed_holds_no_patients_or_staff(seeded_db):
    with seeded_db.connect() as conn:
        assert scalar(conn, "SELECT count(*) FROM users") == 0
        assert scalar(conn, "SELECT count(*) FROM patient_accounts") == 0


def test_loading_twice_changes_nothing(seeded_db):
    with seeded_db.begin() as conn:
        assert load_seed(conn) is False
    with seeded_db.connect() as conn:
        assert scalar(conn, "SELECT count(*) FROM doctors") == 30
        assert scalar(conn, "SELECT count(*) FROM branches") == 2
