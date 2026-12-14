import jwt
from datetime import timedelta
from pwdlib import PasswordHash
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import os
from fastapi.responses import FileResponse
from pathlib import Path
from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, String, DateTime, ForeignKey, Integer, Boolean, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker, Session

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./attendance.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
RIYADH = ZoneInfo("Asia/Riyadh")
JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ALGORITHM = "HS256"

ACCESS_TOKEN_EXPIRE_MINUTES = int(
    os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60")
)

password_hash = PasswordHash.recommended()

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")
class Base(DeclarativeBase):
    pass
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(
        String(100), unique=True, index=True
    )
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(160))
    role: Mapped[str] = mapped_column(String(30), default="hr")
    branch_id: Mapped[int | None] = mapped_column(
        ForeignKey("branches.id"), nullable=True
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True)
class Branch(Base):
    __tablename__ = "branches"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)

class Employee(Base):
    __tablename__ = "employees"
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_number: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(160))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)

class Device(Base):
    __tablename__ = "devices"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)

class Punch(Base):
    __tablename__ = "punches"
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    device_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    punch_type: Mapped[str] = mapped_column(String(20), default="extra")  # check_in / check_out / extra
    source: Mapped[str] = mapped_column(String(20), default="device")
    device_event_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    original_payload: Mapped[str | None] = mapped_column(String(4000), nullable=True)

class PunchIn(BaseModel):
    employee_number: str
    device_code: str
    device_datetime: datetime
    device_event_id: str | None = None

class BranchIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)

class EmployeeIn(BaseModel):
    employee_number: str
    full_name: str
    branch_id: int

class DeviceIn(BaseModel):
    device_code: str
    name: str
    branch_id: int
    model: str | None = None

class PunchEdit(BaseModel):
    punch_type: str
    device_datetime: datetime | None = None

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def assign_daily_type(db: Session, employee_id: int, device_datetime: datetime) -> str:
    local_dt = device_datetime.astimezone(RIYADH) if device_datetime.tzinfo else device_datetime.replace(tzinfo=RIYADH)
    start = datetime(local_dt.year, local_dt.month, local_dt.day, tzinfo=RIYADH)
    end = datetime(local_dt.year, local_dt.month, local_dt.day, 23, 59, 59, 999999, tzinfo=RIYADH)
    existing = db.scalars(
        select(Punch).where(
            Punch.employee_id == employee_id,
            Punch.device_datetime >= start,
            Punch.device_datetime <= end
        ).order_by(Punch.device_datetime.asc(), Punch.id.asc())
    ).all()
    if len(existing) == 0:
        return "check_in"
    if len(existing) == 1:
        return "check_out"
    return "extra"

app = FastAPI(title="SmartAttendance API", version="0.1.0")

@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)

    with SessionLocal() as db:

        username = os.environ["ADMIN_USERNAME"]
        password = os.environ["ADMIN_PASSWORD"]
        full_name = os.getenv("ADMIN_FULL_NAME", "مدير النظام")

        existing = db.scalar(
            select(User).where(User.username == username)
        )

        if not existing:

            admin = User(
                username=username,
                password_hash=password_hash.hash(password),
                full_name=full_name,
                role="admin",
                active=True
            )

            db.add(admin)
            db.commit()

def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db)
):
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "exp"]}
        )

        user_id = int(payload["sub"])

    except (jwt.InvalidTokenError, ValueError, KeyError):
        raise HTTPException(
            status_code=401,
            detail="جلسة غير صالحة أو منتهية",
            headers={"WWW-Authenticate": "Bearer"}
        )

    user = db.get(User, user_id)

    if not user or not user.active:
        raise HTTPException(
            status_code=401,
            detail="الحساب غير متاح"
        )

    return user
def require_admin(
    user: User = Depends(get_current_user)
):
    if user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="ليس لديك صلاحية الوصول"
        )
    return user
@app.get("/")
def home():
    return FileResponse(
        Path(__file__).parent / "static" / "index.html"
    )

@app.get("/health")
def health():
    return {"status": "ok"}

"@app.post(""/branches"", dependencies=[Depends(require_admin)])"
def create_branch(data: BranchIn, db: Session = Depends(get_db)):
    item = Branch(name=data.name.strip())
    db.add(item)
    try:
        db.commit()
        db.refresh(item)
    except Exception:
        db.rollback()
        raise HTTPException(409, "اسم الفرع مستخدم أو تعذر حفظ البيانات")
    return {"id": item.id, "name": item.name}

@app.get("/branches", dependencies=[Depends(require_admin)])
def list_branches(db: Session = Depends(get_db)):
    return [{"id": x.id, "name": x.name} for x in db.scalars(select(Branch).order_by(Branch.id))]

@app.post("/employees", dependencies=[Depends(require_admin)])
def create_employee(data: EmployeeIn, db: Session = Depends(get_db)):
    if not db.get(Branch, data.branch_id):
        raise HTTPException(404, "الفرع غير موجود")
    item = Employee(employee_number=data.employee_number, full_name=data.full_name, branch_id=data.branch_id)
    db.add(item)
    try:
        db.commit()
        db.refresh(item)
    except Exception:
        db.rollback()
        raise HTTPException(409, "رقم الموظف مستخدم أو تعذر حفظ البيانات")
    return {"id": item.id, "employee_number": item.employee_number, "full_name": item.full_name}

@app.get("/employees", dependencies=[Depends(require_admin)])
def list_employees(db: Session = Depends(get_db)):
    return [{
        "id": x.id, "employee_number": x.employee_number,
        "full_name": x.full_name, "branch_id": x.branch_id, "active": x.active
    } for x in db.scalars(select(Employee).order_by(Employee.id))]

@app.post("/devices", dependencies=[Depends(require_admin)])
def create_device(data: DeviceIn, db: Session = Depends(get_db)):
    if not db.get(Branch, data.branch_id):
        raise HTTPException(404, "الفرع غير موجود")
    item = Device(**data.model_dump())
    db.add(item)
    try:
        db.commit()
        db.refresh(item)
    except Exception:
        db.rollback()
        raise HTTPException(409, "رمز الجهاز مستخدم أو تعذر حفظ البيانات")
    return {"id": item.id, "device_code": item.device_code, "name": item.name}

@app.get("/devices", dependencies=[Depends(require_admin)])
def list_devices(db: Session = Depends(get_db)):
    return [{
        "id": x.id, "device_code": x.device_code, "name": x.name,
        "branch_id": x.branch_id, "model": x.model
    } for x in db.scalars(select(Device).order_by(Device.id))]

@app.post("/punches", dependencies=[Depends(require_admin)])
def receive_punch(data: PunchIn, db: Session = Depends(get_db)):
    employee = db.scalar(select(Employee).where(Employee.employee_number == data.employee_number))
    device = db.scalar(select(Device).where(Device.device_code == data.device_code))
    if not employee:
        raise HTTPException(404, "الموظف غير مسجل")
    if not device:
        raise HTTPException(404, "الجهاز غير مسجل")
    if employee.branch_id != device.branch_id:
        raise HTTPException(400, "الموظف والجهاز تابعان لفرعين مختلفين")
    if data.device_event_id:
        duplicate = db.scalar(select(Punch).where(Punch.device_event_id == data.device_event_id))
        if duplicate:
            return {"id": duplicate.id, "status": "duplicate_ignored", "punch_type": duplicate.punch_type}
    punch_type = assign_daily_type(db, employee.id, data.device_datetime)
    item = Punch(
        employee_id=employee.id, device_id=device.id, branch_id=device.branch_id,
        device_datetime=data.device_datetime, punch_type=punch_type,
        source="device", device_event_id=data.device_event_id
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return {"id": item.id, "status": "saved", "punch_type": item.punch_type}

@app.get("/punches", dependencies=[Depends(require_admin)])
def list_punches(db: Session = Depends(get_db)):
    rows = db.scalars(select(Punch).order_by(Punch.device_datetime.desc()).limit(500)).all()
    return [{
        "id": p.id, "employee_id": p.employee_id, "device_id": p.device_id,
        "branch_id": p.branch_id, "device_datetime": p.device_datetime,
        "received_at": p.received_at, "punch_type": p.punch_type, "source": p.source
    } for p in rows]

@app.patch("/punches/{punch_id}", dependencies=[Depends(require_admin)])
def edit_punch(punch_id: int, data: PunchEdit, db: Session = Depends(get_db)):
    if data.punch_type not in {"check_in", "check_out", "extra"}:
        raise HTTPException(400, "نوع البصمة غير صحيح")
    item = db.get(Punch, punch_id)
    if not item:
        raise HTTPException(404, "البصمة غير موجودة")
    item.punch_type = data.punch_type
    if data.device_datetime:
        item.device_datetime = data.device_datetime
    item.source = "manual"
    db.commit()
    return {"status": "updated", "id": item.id}
@app.post("/login")
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db)
):
    user = db.scalar(
        select(User).where(
            User.username == form_data.username
        )
    )

    if (
        not user
        or not user.active
        or not password_hash.verify(
            form_data.password,
            user.password_hash
        )
    ):
        raise HTTPException(
            status_code=401,
            detail="اسم المستخدم أو كلمة المرور غير صحيحة",
            headers={"WWW-Authenticate": "Bearer"}
        )

    expires = datetime.now(timezone.utc) + timedelta(
        minutes=ACCESS_TOKEN_EXPIRE_MINUTES
    )

    token = jwt.encode(
        {
            "sub": str(user.id),
            "role": user.role,
            "exp": expires
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "full_name": user.full_name,
        "role": user.role
    }


@app.get("/me")
def get_my_account(
    user: User = Depends(get_current_user)
):
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "branch_id": user.branch_id
    }
def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db)
):
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "exp"]}
        )

        user_id = int(payload["sub"])

    except (jwt.InvalidTokenError, ValueError, KeyError):
        raise HTTPException(
            status_code=401,
            detail="جلسة غير صالحة أو منتهية",
            headers={"WWW-Authenticate": "Bearer"}
        )

    user = db.get(User, user_id)

    if not user or not user.active:
        raise HTTPException(
            status_code=401,
            detail="الحساب غير متاح"
        )

    return user


@app.get("/me")
def get_my_account(
    user: User = Depends(get_current_user)
):
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "branch_id": user.branch_id
    }
