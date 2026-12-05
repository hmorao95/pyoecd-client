API reference
=============

Client
------

.. autoclass:: pyoecd.OECD
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: pyoecd.Availability

Keys and periods
----------------

.. autofunction:: pyoecd.build_key

.. autofunction:: pyoecd.parse_period

.. data:: pyoecd.KeySpec

   What a ``key`` argument accepts: a key string such as ``USA+DEU.M.LI...AA...H``
   (an empty part is a wildcard, ``+`` joins alternatives), a mapping of
   dimension ids to a code, a ``+``-joined string, a list of codes or ``None``
   (wildcard), or ``None`` for every series of the dataflow.

Errors
------

.. autoclass:: pyoecd.OECDError

.. autoclass:: pyoecd.BotChallengeError

Constants
---------

.. data:: pyoecd.BASE_URL

   Root of the OECD Data Explorer web service,
   ``https://sdmx.oecd.org/public/rest``.

.. data:: pyoecd.RATE_LIMIT

   The request limit every client keeps to: the OECD's 60 downloads an hour,
   counted over every request, so one request a minute. A client built with a
   faster ``requests_per_second`` raises ``pyoecd.RateLimitError``.

.. data:: pyoecd.RESTRICTED_N_OBSERVATIONS

   The dataflows (``AGENCY,ID``) for which the OECD blocks
   ``firstNObservations`` and ``lastNObservations``; the client refuses
   ``first_n``/``last_n`` for them.

Command line
------------

.. autofunction:: pyoecd.main
