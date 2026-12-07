"""Select the local Docker container for the synthetic ledger."""

import os
import re


def ledger_container(fixture):
    """Keep a wizard verification bound to its owned container across Docker calls."""
    container_id = os.getenv('HELP_LEDGER_CONTAINER_ID')
    if container_id is not None:
        if not re.fullmatch(r'[0-9a-f]{64}', container_id):
            raise ValueError('Expected a full local ledger container ID')
        return container_id
    return fixture.replace('_', '-') + '-pg'
