API reference
=============

Every name below is also importable from :mod:`pyoecd` itself
(``from pyoecd import OECD``).

Client (``pyoecd.client``)
--------------------------

.. autoclass:: pyoecd.client.OECD
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, throttle_key, retry_policy, logger,
      error_class, response_encoding, force_user_agent

.. autoclass:: pyoecd.structure.Availability

Keys and periods
----------------

.. autofunction:: pyoecd.keys.build_key

.. autofunction:: pyoecd.periods.parse_period

.. data:: pyoecd.keys.KeySpec

   What a ``key`` argument accepts: a key string such as ``USA+DEU.M.LI...AA...H``
   (an empty part is a wildcard, ``+`` joins alternatives), a mapping of
   dimension ids to a code, a ``+``-joined string, a list of codes or ``None``
   (wildcard), or ``None`` for every series of the dataflow.

Errors (``pyoecd.exceptions``)
------------------------------

.. autoclass:: pyoecd.exceptions.OECDError

.. autoclass:: pyoecd.exceptions.BotChallengeError

.. autoexception:: pyoecd.exceptions.RateLimitError

   wrapkit's error for a client built faster than :data:`pyoecd.client.RATE_LIMIT`.

Constants
---------

.. data:: pyoecd.client.BASE_URL

   Root of the OECD Data Explorer web service,
   ``https://sdmx.oecd.org/public/rest``.

.. data:: pyoecd.client.RATE_LIMIT

   The request limit every client keeps to: the OECD's 60 downloads an hour,
   counted over every request, so one request a minute. A client built with a
   faster ``requests_per_second`` raises ``pyoecd.RateLimitError``.

.. data:: pyoecd.keys.RESTRICTED_N_OBSERVATIONS

   The dataflows (``AGENCY,ID``) for which the OECD blocks
   ``firstNObservations`` and ``lastNObservations``; the client refuses
   ``first_n``/``last_n`` for them.

Command line (``pyoecd.cli``)
-----------------------------

.. autofunction:: pyoecd.cli.main

.. autofunction:: pyoecd.cli.cli
