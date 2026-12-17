from calendar import monthrange
from datetime import datetime


def add_calendar_months(value, months):
    """Return a datetime advanced by calendar months, clamping the day if needed."""
    month_index = value.year * 12 + value.month - 1 + months
    year, month_zero_based = divmod(month_index, 12)
    month = month_zero_based + 1
    day = min(value.day, monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)
