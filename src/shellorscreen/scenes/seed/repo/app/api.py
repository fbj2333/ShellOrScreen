from flask import Blueprint, abort, jsonify, request

bp = Blueprint("api", __name__)

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


def page_args():
    page = max(int(request.args.get("page", 1)), 1)
    size = min(max(int(request.args.get("page_size", DEFAULT_PAGE_SIZE)), 1), MAX_PAGE_SIZE)
    return page, size


@bp.get("/projects")
def list_projects():
    page, size = page_args()
    include_archived = request.args.get("include_archived", "true") == "true"
    projects = query_projects(include_archived=include_archived, page=page, size=size)
    return jsonify([p.to_dict() for p in projects])


@bp.get("/projects/<int:project_id>")
def get_project(project_id: int):
    project = load_project(project_id)
    if project is None:
        abort(404)
    return jsonify(project.to_dict())


@bp.get("/orders")
def list_orders():
    page, size = page_args()
    return jsonify(query_orders(page=page, size=size))


def query_projects(**kwargs):  # pragma: no cover - database access
    raise NotImplementedError


def load_project(project_id):  # pragma: no cover - database access
    raise NotImplementedError


def query_orders(**kwargs):  # pragma: no cover - database access
    raise NotImplementedError
