from fastapi import APIRouter, Depends

from app.schemas import UsuarioActualOut
from app.security import Autenticado, requiere_autenticado

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me", response_model=UsuarioActualOut)
async def usuario_actual(u: Autenticado = Depends(requiere_autenticado)):
    """Permite al cliente web comprobar las credenciales y conocer el rol."""
    return UsuarioActualOut(username=u.username, roles=u.roles)
