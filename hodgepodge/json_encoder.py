import dataclasses
import datetime
import json


class JSONEncoder(json.JSONEncoder):
    """
    A custom JSON encoder that supports:
    
    - `datetime.date` and `datetime.datetime` objects, which are serialized to ISO format strings.
    - `bytes` objects (e.g. binary Parquet columns), which are serialized to hexadecimal strings.
    - dataclasses, which are serialized to dictionaries.
    """
    def default(self, obj):
        if isinstance(obj, bytes):
            return obj.hex()
        elif isinstance(obj, datetime.datetime):
            return obj.isoformat()
        elif isinstance(obj, datetime.date):
            return obj.isoformat()
        elif dataclasses.is_dataclass(obj):
            return dataclasses.asdict(obj)
        else:
            return super().default(obj)
