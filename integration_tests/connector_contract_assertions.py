"""Assert the JSON Schema keywords used by the three dependency-free fixtures."""

from datetime import datetime
import json
from pathlib import Path
import re


KEYWORDS = {
    '$schema', '$id', 'type', 'const', 'enum', 'properties', 'required',
    'additionalProperties', 'pattern', 'format', 'oneOf',
}
TYPES = {'object': dict, 'string': str, 'boolean': bool}


def load_contract(name):
    path = Path('contracts/connectors') / (name + '.v1.0.schema.json')
    schema = json.loads(path.read_text(encoding='utf-8'))
    if schema['$schema'] != 'https://json-schema.org/draft/2020-12/schema':
        raise AssertionError('Expected the fixture to declare JSON Schema Draft 2020-12')
    return schema


def matches(schema, value):
    unsupported = schema.keys() - KEYWORDS
    if unsupported:
        raise AssertionError(f'Extend the fixture assertions for schema keywords {sorted(unsupported)}')
    if 'type' in schema and type(value) is not TYPES[schema['type']]:
        return False
    if 'const' in schema and schema['const'] != value:
        return False
    if 'enum' in schema and value not in schema['enum']:
        return False
    if 'pattern' in schema and re.search(schema['pattern'], value) is None:
        return False
    if 'format' in schema:
        if schema['format'] != 'date-time':
            raise AssertionError(f'Unrecognised asserted format {schema["format"]}')
        try:
            if datetime.fromisoformat(value).tzinfo is None:
                return False
        except ValueError:
            return False
    if isinstance(value, dict):
        properties = schema.get('properties', {})
        if set(schema.get('required', [])) - value.keys():
            return False
        if schema.get('additionalProperties') is False and value.keys() - properties.keys():
            return False
        if any(not matches(subschema, value[key]) for key, subschema in properties.items() if key in value):
            return False
    if 'oneOf' in schema and sum(matches(option, value) for option in schema['oneOf']) != 1:
        return False
    return True
