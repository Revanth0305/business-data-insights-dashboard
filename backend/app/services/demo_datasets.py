import csv
import io
from datetime import date, timedelta


DEMO_CATALOG = {
    "karnataka_leads": {
        "name": "Demo · Karnataka Business Leads (120)",
        "filename": "demo_karnataka_leads.csv",
        "description": "120 B2B leads across Bangalore, Mysore, Dharwad, Uttar Kannada, Davangere, and Mangalore with street addresses and deal values.",
    },
    "saas_revenue": {
        "name": "Demo · SaaS Global Revenue (2026)",
        "filename": "demo_saas_revenue.csv",
        "description": "12-month SaaS revenue, orders, and active users across North America, Europe, Asia Pacific, and Latin America.",
    },
    "ecommerce_orders": {
        "name": "Demo · E-Commerce Product Orders",
        "filename": "demo_ecommerce_orders.csv",
        "description": "90 product orders with categories, regions, units sold, and revenue.",
    },
}


def generate_demo_csv(demo_key: str) -> bytes:
    if demo_key == "karnataka_leads":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["lead_id", "company", "industry", "address", "deal_value", "stage"])
        locations = [
            ("100 Feet Rd, Indiranagar, Bangalore 560038", 42),
            ("MG Road, Shivajinagar, Bangalore 560001", 18),
            ("Sayyaji Rao Rd, Mysore 570001", 22),
            ("PB Road, Vidyanagar, Dharwad 580001", 14),
            ("Karwar Port Rd, Uttar Kannada 581301", 10),
            ("MCC B Block, Davangere 577004", 8),
            ("Hampankatta, Mangalore 575001", 6),
        ]
        industries = ["FinTech", "SaaS", "Logistics", "Manufacturing", "RetailTech"]
        stages = ["Qualified", "Proposal", "Negotiation", "Closed Won"]
        idx = 1
        for addr, count in locations:
            for j in range(count):
                w.writerow([
                    f"LD-{1000 + idx}",
                    f"Vertex {industries[idx % len(industries)]} #{idx}",
                    industries[idx % len(industries)],
                    f"{10 + j} {addr}",
                    1200 + ((idx * 375) % 8500),
                    stages[idx % len(stages)],
                ])
                idx += 1
        return buf.getvalue().encode("utf-8")

    if demo_key == "saas_revenue":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["order_date", "region", "plan", "revenue", "orders", "active_users"])
        regions = [
            ("North America", 1.45),
            ("Europe", 1.05),
            ("Asia Pacific", 0.95),
            ("Latin America", 0.42),
        ]
        plans = ["Enterprise", "Pro", "Starter"]
        for m in range(1, 13):
            dt = date(2026, m, 15).isoformat()
            seasonal = 1.38 if m == 11 else (1.0 + m * 0.045)
            for r_idx, (reg, mult) in enumerate(regions):
                rev = round(18500 * mult * seasonal + (r_idx * 420), 2)
                orders = int(180 * mult * seasonal)
                users = int(4200 * mult * seasonal)
                w.writerow([dt, reg, plans[(m + r_idx) % len(plans)], rev, orders, users])
        return buf.getvalue().encode("utf-8")

    if demo_key == "ecommerce_orders":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["order_date", "category", "product", "region", "units", "revenue", "status"])
        products = [
            ("Electronics", "Pro Studio Headset", 240),
            ("Electronics", "4K Ultrawide Monitor", 680),
            ("Electronics", "Mechanical Keyboard", 150),
            ("Software", "Analytics Suite Seat", 320),
            ("Software", "Team Collaboration Pack", 490),
            ("Accessories", "USB-C Dock Hub", 110),
            ("Accessories", "Ergonomic Stand", 85),
        ]
        regions = ["West", "East", "North", "South"]
        statuses = ["Paid", "Paid", "Paid", "Shipped", "Pending"]
        start = date(2026, 7, 1)
        for i in range(90):
            cat, prod, price = products[i % len(products)]
            units = 1 + (i * 3) % 8
            w.writerow([
                (start + timedelta(days=i * 2)).isoformat(),
                cat,
                prod,
                regions[i % len(regions)],
                units,
                round(units * price, 2),
                statuses[i % len(statuses)],
            ])
        return buf.getvalue().encode("utf-8")

    raise ValueError(f"Unknown demo dataset '{demo_key}'.")
