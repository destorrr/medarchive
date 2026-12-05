"""Optional date filters accept empty HTML input values."""
from datetime import date
from typing import Annotated

from pydantic import BeforeValidator

OptionalFilterDate = Annotated[date | None, BeforeValidator(lambda value: None if value == "" else value)]
