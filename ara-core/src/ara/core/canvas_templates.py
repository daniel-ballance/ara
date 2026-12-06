"""Compatibility facade for the Canvas template library."""
from ara.core.template_library.discovery import (
    discover_canvas_templates as discover_canvas_templates,
    load_canvas_template_file as load_canvas_template_file,
    search_canvas_templates as search_canvas_templates,
)
from ara.core.template_library.export import (
    ExportedCanvasTemplate as ExportedCanvasTemplate,
    dump_canvas_template_yaml as dump_canvas_template_yaml,
    export_canvas_state_to_template as export_canvas_state_to_template,
)
from ara.core.template_library.files import (
    user_canvases_dir as user_canvases_dir,
    workspace_canvases_dir as workspace_canvases_dir,
)
from ara.core.template_library.resolution import (
    resolve_template_pages_and_data as resolve_template_pages_and_data,
    resolve_template_tiles_and_data as resolve_template_tiles_and_data,
)
from ara.core.template_library.spec import (
    MAX_TEMPLATE_FILE_BYTES as MAX_TEMPLATE_FILE_BYTES,
    TEMPLATE_FILE_SUFFIXES as TEMPLATE_FILE_SUFFIXES,
    TEMPLATE_NAME_RE as TEMPLATE_NAME_RE,
    TEMPLATE_SCHEMA_VERSION as TEMPLATE_SCHEMA_VERSION,
    TILE_ID_RE as TILE_ID_RE,
    CanvasTemplateError as CanvasTemplateError,
    CanvasTemplateLoadError as CanvasTemplateLoadError,
    CanvasTemplatePage as CanvasTemplatePage,
    CanvasTemplateSpec as CanvasTemplateSpec,
    CanvasTemplateSummary as CanvasTemplateSummary,
    CanvasTemplateTile as CanvasTemplateTile,
    LoadedCanvasTemplate as LoadedCanvasTemplate,
    TemplateApplyMode as TemplateApplyMode,
    TemplateScope as TemplateScope,
    TemplateSource as TemplateSource,
    normalize_template_name as normalize_template_name,
)
from ara.core.template_library.storage import (
    delete_canvas_template_file as delete_canvas_template_file,
    save_canvas_template_file as save_canvas_template_file,
)
from ara.core.template_library.validation import (
    validate_canvas_template_spec as validate_canvas_template_spec,
)
