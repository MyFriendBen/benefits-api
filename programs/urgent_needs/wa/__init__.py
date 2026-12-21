from ..base import UrgentNeedFunction
from .wa_eceap import WaEceap

wa_urgent_need_functions: dict[str, type[UrgentNeedFunction]] = {
    "wa_eceap": WaEceap,
}
