"""API endpoint index served at "/" and "/api/" (HTML, or JSON with ?format=json or
Accept: application/json).

The list is read from the live URLconf with django.urls.get_resolver() on every request,
walking included and nested URLconfs, and numbered in the order Django tries the patterns.
Nothing is listed by hand:

* methods - the HTTP handlers the view class implements (DRF APIViews / generic views;
            a ViewSet's mapped actions are its handlers on the as_view() callback)
* auth    - from the permissions the view applies to each method: Public (AllowAny / none),
            API key (the X-API-Key permission of the server-to-server APIs) or JWT
* link    - for routes without path parameters (parameterised ones are shown, never filled in)
* group   - the route's API prefix, read from the URLconf: an include mounted at its own
            prefix (api/accounts/, api/v1/, ...) is one group; for apps mounted at plain api/
            the group is the child route's first path segment (api/projects/, api/client/, ...)

Left out: the admin site, static/media serving, and the routes matching the
ENDPOINT_INDEX_EXCLUDE patterns (developer-only and test routes). No settings, secrets or
data are shown - only routes, view names and route names.

Served while ENDPOINT_INDEX_ENABLED is true (default: DEBUG); otherwise both URLs are 404.
"""
import re
from types import SimpleNamespace
from urllib.parse import quote

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import URLPattern, URLResolver, get_resolver, resolve
from django.urls.converters import get_converters

METHOD_ORDER = ["GET", "POST", "PUT", "PATCH", "DELETE"]
_HIDDEN_METHODS = {"options", "head", "trace"}
_PARAM_RX = re.compile(r"<[^>]+>|\(\?P<")
_ROUTE_PARAM_RX = re.compile(r"<(?:(?P<converter>[^:<>]+):)?(?P<name>[^<>]+)>")
_DEFAULT_EXCLUDE = (
    r"^admin/",                      # Django admin has its own UI
    r"^favicon\.ico$",
    r"(^|/)emails/preview/",         # DEBUG-only email template previews
    r"^api/test/$",                  # test / diagnostic routes
    r"^api/test-email/$",
    r"^api/roles/cache-test/$",
)


def is_enabled():
    return getattr(settings, "ENDPOINT_INDEX_ENABLED", settings.DEBUG)


def _exclude_patterns():
    return [re.compile(rx) for rx in getattr(settings, "ENDPOINT_INDEX_EXCLUDE", _DEFAULT_EXCLUDE)]


# --------------------------------------------------------------------------- view introspection
def _view_class(callback):
    cls = getattr(callback, "view_class", None) or getattr(callback, "cls", None)
    return cls if cls is not None and hasattr(cls, "http_method_names") else None


def _methods(callback, view_cls):
    actions = getattr(callback, "actions", None)  # DRF ViewSet: {"get": "list", "post": "create"}
    if actions:
        names = [m for m in actions]
    elif view_cls is not None:
        names = [m for m in view_cls.http_method_names if m not in _HIDDEN_METHODS and hasattr(view_cls, m)]
    else:
        return ["ANY"]  # a plain function view receives every method and decides itself
    upper = {m.upper() for m in names}
    return [m for m in METHOD_ORDER if m in upper] + sorted(upper - set(METHOD_ORDER))


def _flatten(perms):
    for perm in perms or []:
        if hasattr(perm, "op1"):            # `A & B` / `A | B`, instantiated
            yield from _flatten([perm.op1, getattr(perm, "op2", None)])
        elif hasattr(perm, "op1_class"):    # the same, as declared on the class
            yield from _flatten([perm.op1_class, perm.op2_class])
        elif perm is not None:
            yield perm if isinstance(perm, type) else type(perm)


def _permissions_for(callback, view_cls, method):
    """The permission classes the view applies to `method` (get_permissions() may vary by method)."""
    try:
        view = view_cls(**getattr(callback, "view_initkwargs", {}) or {})
        view.request = SimpleNamespace(method=method, user=AnonymousUser(), query_params={}, GET={}, data={})
        view.args, view.kwargs, view.format_kwarg = (), {}, None
        return list(_flatten(view.get_permissions()))
    except Exception:
        return list(_flatten(getattr(view_cls, "permission_classes", None)))


def _auth_kind(callback, view_cls, method):
    if view_cls is None or not hasattr(view_cls, "get_permissions"):
        return "Public"
    names = [p.__name__ for p in _permissions_for(callback, view_cls, method)]
    if any(re.search(r"api_?key", n, re.I) for n in names):
        return "API key"
    if not names or set(names) <= {"AllowAny"}:
        return "Public"
    return "JWT"


def _auth(callback, view_cls, methods):
    by_method = {m: _auth_kind(callback, view_cls, m if m != "ANY" else "GET") for m in methods}
    kinds = list(dict.fromkeys(by_method.values()))
    if len(kinds) == 1:
        return kinds[0], by_method
    label = "; ".join(f"{k} ({', '.join(m for m, v in by_method.items() if v == k)})" for k in kinds)
    return label, by_method


def _app_label(module_name):
    config = apps.get_containing_app_config(module_name or "")
    return config.label if config is not None else (module_name or "").split(".")[0]


# --------------------------------------------------------------------------- discovery
def discover_endpoints():
    """Every shown endpoint, in the order Django tries the URL patterns."""
    excluded = _exclude_patterns()
    rows = []

    def walk(patterns, segments, app):
        for p in patterns:
            if isinstance(p, URLResolver):
                module = getattr(p.urlconf_module, "__name__", None)
                walk(p.url_patterns, segments + [str(p.pattern)], _app_label(module) if module else app)
                continue
            if not isinstance(p, URLPattern):
                continue
            callback = p.callback
            route = "".join(segments) + str(p.pattern)
            if (callback is endpoint_index_view
                    or callback.__module__.startswith("django.views.static")
                    or any(rx.search(route) for rx in excluded)):
                continue
            view_cls = _view_class(callback)
            target = view_cls or callback
            methods = _methods(callback, view_cls)
            auth, auth_by_method = _auth(callback, view_cls, methods)
            has_params = bool(_PARAM_RX.search(route))
            parameters = [
                {"name": match.group("name"), "converter": match.group("converter") or "str"}
                for match in _ROUTE_PARAM_RX.finditer(route)
            ]
            rows.append({
                "number": len(rows) + 1,
                "pattern": route,
                "segments": segments + [str(p.pattern)],
                "name": p.name or "",
                "view": f"{target.__module__}.{getattr(target, '__qualname__', target.__name__)}",
                "methods": methods,
                "auth": auth,
                "auth_by_method": auth_by_method,
                "url": "/" + route if not has_params else None,
                "app": app or _app_label(target.__module__),
                "parameters": parameters,
                "parameterized": has_params,
                "group": _group_for(segments + [str(p.pattern)]),
            })

    walk(get_resolver().url_patterns, [], "")
    return rows


def _group_for(segments):
    """The API group of a route, from its URLconf segments (include prefixes + own pattern).

    ["api/accounts/", "login/"]           -> "api/accounts/"  (include with its own prefix)
    ["api/v1/", "projects/"]              -> "api/v1/"
    ["api/", "projects/<int:pk>/budget/"] -> "api/projects/"  (include mounted at plain api/)
    ["api/schema/"]                       -> "api/schema/"    (top-level route)
    Routes outside api/ have no group.
    """
    route = "".join(segments)
    if not route.startswith("api/"):
        return None
    if len(segments) > 1 and segments[0].startswith("api/") and segments[0] != "api/":
        return segments[0]
    first = route[len("api/"):].lstrip("^").split("/", 1)[0]
    return f"api/{first}/" if first else None


def discover_groups(endpoints=None):
    """[{prefix, count, urlconfs, endpoints}] in the order Django first reaches each group."""
    endpoints = discover_endpoints() if endpoints is None else endpoints
    groups = {}
    for endpoint in endpoints:
        if endpoint["group"] is None:
            continue
        group = groups.setdefault(endpoint["group"], {"prefix": endpoint["group"], "apps": [], "endpoints": []})
        group["endpoints"].append(endpoint)
        if endpoint["app"] not in group["apps"]:
            group["apps"].append(endpoint["app"])
    for group in groups.values():
        group["count"] = len(group["endpoints"])
        group["number"] = list(groups).index(group["prefix"]) + 1
    return list(groups.values())


def _public(endpoint):
    return {k: v for k, v in endpoint.items() if k != "segments"}


def _wants_json(request):
    if request.GET.get("format") == "json":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


def _open_parameterized_endpoint(request):
    template = request.POST.get("_endpoint_template", "")
    matches = list(_ROUTE_PARAM_RX.finditer(template))
    if not matches:
        return HttpResponseBadRequest("Invalid parameterized endpoint.")

    converters = get_converters()
    for match in matches:
        name = match.group("name")
        converter_name = match.group("converter") or "str"
        value = request.POST.get(name, "").strip()
        converter = converters.get(converter_name)
        if not value or converter is None:
            return HttpResponseBadRequest("A valid value is required for every parameter.")
        if re.fullmatch(converter.regex, value) is None:
            return HttpResponseBadRequest(f"Invalid value for {name}.")

    built = template
    for match in reversed(matches):
        name = match.group("name")
        converter_name = match.group("converter") or "str"
        value = request.POST.get(name, "").strip()
        safe = "/" if converter_name == "path" else ""
        built = built[:match.start()] + quote(value, safe=safe) + built[match.end():]

    try:
        resolve("/" + built.lstrip("/"))
    except Exception:
        return HttpResponseBadRequest("The constructed URL does not match an existing endpoint.")
    return HttpResponseRedirect("/" + built.lstrip("/"))


def endpoint_index_view(request):
    if not is_enabled():
        raise Http404("The endpoint index is disabled (ENDPOINT_INDEX_ENABLED).")
    if request.method == "POST":
        return _open_parameterized_endpoint(request)
    if request.method not in ("GET", "HEAD"):
        return HttpResponseBadRequest("Unsupported method.")
    endpoints = discover_endpoints()
    groups = discover_groups(endpoints)
    prefix = (request.GET.get("prefix") or "").strip()
    if prefix:
        prefix = "/" + prefix.strip("/") + "/"
        prefix = prefix.lstrip("/")
        selected = next((g for g in groups if g["prefix"] == prefix), None)
        if selected is None:
            raise Http404("Unknown API group.")
    if _wants_json(request):
        if prefix:
            return JsonResponse({
                "title": "Project Budgeting API",
                "urlconf": settings.ROOT_URLCONF,
                "prefix": prefix,
                "count": selected["count"],
                "apps": selected["apps"],
                "endpoints": [_public(e) for e in selected["endpoints"]],
            }, json_dumps_params={"indent": 2})
        return JsonResponse({
            "title": "Project Budgeting API",
            "urlconf": settings.ROOT_URLCONF,
            "count": len(endpoints),
            "group_count": len(groups),
            # Each group with its child endpoints (the HTML main page shows only the groups).
            "groups": [{**{k: v for k, v in g.items() if k != "endpoints"},
                        "endpoints": [_public(e) for e in g["endpoints"]]} for g in groups],
            # The same endpoints as one list in Django's matching order (kept for existing clients).
            "endpoints": [_public(e) for e in endpoints],
        }, json_dumps_params={"indent": 2})
    context = {
        "groups": groups,
        "selected": selected if prefix else None,
        "prefix": prefix if prefix else None,
        "urlconf": settings.ROOT_URLCONF,
        "path": request.path,
        "endpoints": endpoints,
    }
    return render(request, "core/endpoint_index.html", context)
