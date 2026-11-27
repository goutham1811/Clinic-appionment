"""Demo clinic data. Everything here is invented: no real people, phones or addresses.

Shape (plan A2, A7, section A.2): 2 branches, 3 shifts, 10 specialties offered at both
branches, 1 to 2 doctors per specialty per branch (30 doctors), each doctor on one shift with
a weekly pattern that includes days off. Most specialties have no overnight cover.
"""

from datetime import time

SHIFTS = [
    # name, start, end, crosses_midnight
    ("Morning 06:00-14:00", time(6, 0), time(14, 0), False),
    ("Afternoon 14:00-22:00", time(14, 0), time(22, 0), False),
    ("Overnight 22:00-06:00", time(22, 0), time(6, 0), True),
]
MORNING, AFTERNOON, OVERNIGHT = 0, 1, 2  # indexes into SHIFTS

BRANCHES = [
    {
        "name": "Riverside Branch",
        "address": "1 Demo Road, Sampletown",
        "phone": "+91 00000 00001",
        "emergency_contact": "+91 00000 00101",
    },
    {
        "name": "Hillcrest Branch",
        "address": "2 Example Street, Testville",
        "phone": "+91 00000 00002",
        "emergency_contact": "+91 00000 00102",
    },
]
STAFFED_HOURS = {"days": "daily", "from": "08:00", "to": "20:00"}

# name, consultation fee in INR, consultation minutes
SPECIALTIES = [
    ("General Medicine", 500, 30),
    ("Pediatrics", 600, 30),
    ("Gynecology", 800, 30),
    ("Orthopedics", 800, 30),
    ("Dermatology", 700, 30),
    ("Cardiology", 1000, 30),
    ("ENT", 600, 30),
    ("Ophthalmology", 600, 30),
    ("Dentistry", 500, 30),
    ("Neurology", 1000, 45),
]

# Specialty index -> shifts of its doctors at every branch. The first doctor works the morning
# (even index) or afternoon (odd index); five specialties have a second doctor. Only General
# Medicine and Pediatrics have overnight cover.
DOCTOR_SHIFTS = {
    0: [MORNING, OVERNIGHT],
    1: [AFTERNOON, OVERNIGHT],
    2: [MORNING, AFTERNOON],
    3: [MORNING],
    4: [MORNING],
    5: [AFTERNOON, MORNING],
    6: [MORNING],
    7: [AFTERNOON, MORNING],
    8: [MORNING],
    9: [AFTERNOON],
}
# Branch 1 doctors take names from the first 15, Branch 2 from the second 15 (in order).
DOCTOR_NAMES = [
    "Dr. Asha Verma", "Dr. Rohan Mehta", "Dr. Meera Iyer", "Dr. Kabir Nair", "Dr. Isha Rao",
    "Dr. Arjun Menon", "Dr. Nisha Kapoor", "Dr. Vikram Shah", "Dr. Pooja Desai", "Dr. Sameer Joshi",
    "Dr. Anita Bose", "Dr. Rahul Sen", "Dr. Divya Pillai", "Dr. Karan Malhotra", "Dr. Lata Reddy",
    "Dr. Farah Khan", "Dr. Manish Gupta", "Dr. Tara Singh", "Dr. Yash Patel", "Dr. Neha Kulkarni",
    "Dr. Omar Siddiqui", "Dr. Rekha Nambiar", "Dr. Sunil Das", "Dr. Alka Chopra", "Dr. Dev Bhatt",
    "Dr. Hema Krishnan", "Dr. Imran Ali", "Dr. Jaya Menon", "Dr. Kunal Arora", "Dr. Leena Thomas",
]  # fmt: skip
