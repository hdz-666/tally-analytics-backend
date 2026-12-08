from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.database import create_pool, close_pool
from app.core.auth import ADMIN, ROLES, STAFF, require_roles
from app.routers import (
    folder_analysis,
    forecast,
    ledger,
    order_book,
    profit,
    purchases,
    sales,
    stock,
    users,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_pool()
    yield
    await close_pool()


app = FastAPI(title="Tally Analytics API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Every router needs a signed-in user with a role; each list below is who
# may reach it. Finer per-endpoint rules live in the routers themselves.
_all_roles = [Depends(require_roles(*ROLES))]
_staff = [Depends(require_roles(*STAFF))]
_admin = [Depends(require_roles(ADMIN))]

app.include_router(
    stock.router, prefix="/api/stock", tags=["stock"], dependencies=_all_roles
)
app.include_router(
    sales.router, prefix="/api/sales", tags=["sales"], dependencies=_all_roles
)
app.include_router(
    purchases.router,
    prefix="/api/purchases",
    tags=["purchases"],
    dependencies=_admin,
)
app.include_router(
    forecast.router,
    prefix="/api/forecast",
    tags=["forecast"],
    dependencies=_staff,
)
app.include_router(
    ledger.router,
    prefix="/api/ledger",
    tags=["ledger"],
    dependencies=_admin,
)
app.include_router(
    profit.router,
    prefix="/api/profit",
    tags=["profit"],
    dependencies=_admin,
)
app.include_router(
    folder_analysis.router,
    prefix="/api/folder-analysis",
    tags=["folder-analysis"],
    dependencies=_admin,
)
app.include_router(
    order_book.router,
    prefix="/api/order-book",
    tags=["order-book"],
    dependencies=_all_roles,
)
app.include_router(
    users.me_router, prefix="/api/me", tags=["users"], dependencies=_all_roles
)
app.include_router(
    users.router, prefix="/api/users", tags=["users"], dependencies=_admin
)


@app.get("/health")
async def health():
    return {"status": "ok"}
