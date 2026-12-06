"""Assemble Canvas routes with static routes ahead of parameterized routes."""

from starlette.routing import Route

from ara.core.http.canvas_actions import canvas_actions_routes
from ara.core.http.canvas_modules import canvas_modules_routes
from ara.core.http.canvas_pages import canvas_pages_routes
from ara.core.http.canvas_surfaces import canvas_surfaces_routes
from ara.core.http.canvas_templates import canvas_templates_routes
from ara.core.http.common import ServerContext
from ara.core.http.routes_ops import ops_routes


def build_canvas_routes(ctx: ServerContext) -> list[Route]:
    library, template_actions = canvas_templates_routes(ctx)
    surfaces, instance_routes = canvas_surfaces_routes(ctx)
    pages, move_tile = canvas_pages_routes(ctx)
    promote, restore, dismiss = instance_routes
    return [
        *library, *surfaces, *template_actions, *pages,
        promote, move_tile, restore, dismiss, *canvas_actions_routes(ctx),
        *canvas_modules_routes(ctx), *ops_routes(ctx),
    ]
