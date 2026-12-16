"""Presentation of web errors. Only explicit, non-secret fields survive a rejected POST."""
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException


def wants_html(request):
    if request.url.path.startswith("/api/"):
        return False
    return (request.headers.get("hx-request") == "true"
            or "text/html" in request.headers.get("accept", "").lower())


def reject_field(request, field, message, **values):
    request.state.feedback = {"field": field, "message": message, "values": values}


def install_feedback(app):
    def error_page(request, status, headers=None):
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
                     "message": messages.get(status, "Не удалось выполнить операцию.")},
            headers={**(headers or {}), "Cache-Control": "no-store", "Vary": "Accept, HX-Request"},
        )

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
