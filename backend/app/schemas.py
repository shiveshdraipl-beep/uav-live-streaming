from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=1024)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=12, max_length=1024)
    role: str = Field(pattern=r"^(admin|operator|viewer)$")


class UserUpdateRequest(BaseModel):
    role: str | None = Field(default=None, pattern=r"^(admin|operator|viewer)$")
    disabled: bool | None = None


class PasswordResetRequest(BaseModel):
    password: str = Field(min_length=12, max_length=1024)


class DashboardConfigRequest(BaseModel):
    title: str = Field(min_length=1, max_length=60)
    city: str = Field(default="", max_length=80)
    state: str = Field(default="", max_length=80)
