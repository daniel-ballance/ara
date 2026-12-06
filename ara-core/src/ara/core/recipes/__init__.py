"""Versioned read-only Query Recipes for deterministic multi-source Canvas modules."""

lazy from ara.core.recipes.executor import RecipeExecutor
from ara.core.recipes.runtime import (
    RecipeRunResult,
    SourceOutcome,
    resolve_source_args,
    run_recipe_transform,
)
from ara.core.recipes.spec import (
    MAX_RECIPE_PAGES,
    MAX_RECIPE_SOURCES,
    MAX_RECIPES_PER_TEMPLATE,
    MAX_TRANSFORM_CODE_BYTES,
    RECIPE_SCHEMA_VERSION,
    QueryRecipe,
    RecipeError,
    RecipeSource,
    RecipeTileBinding,
    normalize_recipe_name,
    strip_live_recipe_tile_data,
    validate_recipes_map,
    validate_transform_code,
)

__all__ = [
    "MAX_RECIPES_PER_TEMPLATE",
    "MAX_RECIPE_PAGES",
    "MAX_RECIPE_SOURCES",
    "MAX_TRANSFORM_CODE_BYTES",
    "RECIPE_SCHEMA_VERSION",
    "QueryRecipe",
    "RecipeError",
    "RecipeExecutor",
    "RecipeRunResult",
    "RecipeSource",
    "RecipeTileBinding",
    "SourceOutcome",
    "normalize_recipe_name",
    "resolve_source_args",
    "run_recipe_transform",
    "strip_live_recipe_tile_data",
    "validate_recipes_map",
    "validate_transform_code",
]
