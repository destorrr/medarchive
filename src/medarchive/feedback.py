"""Presentation of web errors. Only explicit, non-secret fields survive a rejected POST."""
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException


def wants_html(request):
    if request.url.path.startswith("/api/"):
        return False
    return (request.headers.get("hx-request") == "true"
            or "text/html" in request.headers.get("accept", "").lower())


def reject_field(request, field, message, **values):
    request.state.feedback = {"field": field, "message": message, "values": values}


def install_feedback(app):
    def error_page(request, status, headers=None, *, message=None, packing_box=None):
        messages = {
            401: "Сеанс завершён. Войдите снова.",
            403: "У вас нет доступа к этой операции.",
            404: "Страница или объект недоступны.",
            409: "Данные изменились. Проверьте текущее состояние.",
            422: "Проверьте заполнение обязательных полей.",
        }
        return app.state.templates.TemplateResponse(
            request=request, name="access_error.html", status_code=status,
            context={"status": status, "fragment": request.headers.get("hx-request") == "true",
                     "packing_box": packing_box,
                     "message": message or messages.get(status, "Не удалось выполнить операцию.")},
            headers={**(headers or {}), "Cache-Control": "no-store", "Vary": "Accept, HX-Request"},
        )

    @app.exception_handler(DBAPIError)
    async def database_error(request, exc):
        # PostgreSQL has aborted this transaction, including on deferred COMMIT.
        # Leave other failures (including uncertain commit outcomes) alone.
        if getattr(exc.orig, "sqlstate", None) != "40P01":
            raise exc
        message = "Конфликт одновременных изменений. Повторите операцию."
        headers = {"Cache-Control": "no-store", "X-Medarchive-Conflict": "retry"}
        if wants_html(request):
            return error_page(request, 409, headers, message=message,
                              packing_box=getattr(request.state, "packing_box", None))
        return JSONResponse({"detail": message}, status_code=409, headers=headers)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        if exc.status_code >= 400 and wants_html(request):
            return error_page(request, exc.status_code, exc.headers)
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if wants_html(request):
            return error_page(request, 422)
        return await request_validation_exception_handler(request, exc)
