"""HTTP layer for `ara serve`: request models, shared plumbing, middleware, and route builders.

`ara.core.server.create_agui_app` assembles these `build_*_routes(ctx)` groups into one
Starlette app. Every module here stays UI-framework-free.
"""
