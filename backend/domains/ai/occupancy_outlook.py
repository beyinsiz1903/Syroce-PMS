"""Occupancy outlook for the front desk, taken from reservations on the books."""


def occupancy_outlook(metrics: list[dict], upcoming_bookings: int) -> dict:
    """Shape canonical daily metrics; the first row is the open business day.

    Known reservations are the floor of future occupancy. Nothing is added for
    demand that no reservation supports, so a guest who leaves tomorrow leaves
    tomorrow at zero.
    """
    rates = [float(row["occupancy_rate"]) for row in metrics]
    next_week = rates[1:8]
    return {
        "business_date": metrics[0]["date"] if metrics else None,
        "total_rooms": metrics[0]["total_rooms"] if metrics else 0,
        "current_occupancy": rates[0] if rates else 0,
        "upcoming_bookings": upcoming_bookings,
        "prediction": {
            "tomorrow_prediction": round(rates[1], 1) if len(rates) > 1 else None,
            "next_week_prediction": round(sum(next_week) / len(next_week), 1) if next_week else None,
            "source": "on_the_books",
        },
        "predictions": [
            {"date": row["date"], "occupied_rooms": row["occupied_rooms"], "occupancy_pct": row["occupancy_rate"]}
            for row in metrics
        ],
    }
