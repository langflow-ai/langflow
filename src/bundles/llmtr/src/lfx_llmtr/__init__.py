"""lfx-llmtr: LLMTR model-provider bundle.

Distribution unit ``lfx-llmtr``. At runtime Langflow's loader discovers the
``extension.json`` shipped alongside this ``__init__.py`` and registers its
``providers[]`` entry, merging an **LLMTR** provider into the unified model
system. The provider exposes only the required ``LLMTR_API_KEY`` secret, routes
chat requests to the fixed ``https://llmtr.com/v1`` API root through a small
``ChatOpenAI`` wrapper, and discovers chat models from LLMTR's public
``https://llmtr.com/v1/models`` catalog without credentials.
"""
