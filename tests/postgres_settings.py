# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Settings for the PostgreSQL tier (`make test-postgres`): behaviour SQLite cannot show, e.g. row locks."""

import os
from uuid import uuid4

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from tests.settings import *  # noqa: F403

_url = os.environ.get("DATABASE_URL") or os.environ.get("ENRICHMENT_TEST_DATABASE_URL")
if not _url:
    raise ImproperlyConfigured("Set DATABASE_URL or ENRICHMENT_TEST_DATABASE_URL to a PostgreSQL URL.")
_database = dj_database_url.parse(_url, test_options={"NAME": f"test_enrichment_{uuid4().hex}"})
if _database["ENGINE"] != "django.db.backends.postgresql":
    raise ImproperlyConfigured("The PostgreSQL tier requires a PostgreSQL database URL.")
DATABASES = {"default": _database}
