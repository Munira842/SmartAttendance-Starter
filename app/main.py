import hashlib
import jwt
from datetime import timedelta, date, time
from io import BytesIO
from openpyxl import Workbook
from fastapi.responses import StreamingResponse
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
if DATABASE_URL.startswith(("postgres://", "postgresql://")):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL.split("://", 1)[1]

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

    if not user or not user.active or payload.get("pwd") != hashlib.sha256(user.password_hash.encode()).hexdigest():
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
def require_reader(user: User = Depends(get_current_user)):
    if user.role not in {"admin", "hr", "branch"} or (user.role == "branch" and user.branch_id is None):
        raise HTTPException(403, "ليس لديك صلاحية الوصول")
    return user

def require_editor(user: User = Depends(require_reader)):
    if user.role not in {"admin", "hr"}:
        raise HTTPException(403, "ليس لديك صلاحية التعديل")
    return user

def allowed_branch(user, branch_id=None):
    if user.role == "branch":
        if branch_id is not None and branch_id != user.branch_id:
            raise HTTPException(403, "لا يمكنك الوصول إلى فرع آخر")
        return user.branch_id
    return branch_id

def scoped(stmt, model, user):
    if user.role == "branch":
        column = model.id if model is Branch else model.branch_id
        stmt = stmt.where(column == user.branch_id)
    return stmt

class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=100)
    full_name: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=12, max_length=128)
    role: str
    branch_id: int | None = None

class UserUpdate(BaseModel):
    active: bool | None = None
    password: str | None = Field(default=None, min_length=12, max_length=128)

@app.get("/users", dependencies=[Depends(require_admin)])
def list_users(db: Session = Depends(get_db)):
    return [{"id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role, "branch_id": u.branch_id, "active": u.active} for u in db.scalars(select(User).order_by(User.id))]

@app.post("/users", dependencies=[Depends(require_admin)])
def create_user(data: UserCreate, db: Session = Depends(get_db)):
    if data.role not in {"hr", "branch"} or not data.username.strip() or not data.full_name.strip():
        raise HTTPException(400, "بيانات الحساب غير صحيحة")
    if data.role == "branch" and (data.branch_id is None or not db.get(Branch, data.branch_id)):
        raise HTTPException(400, "اختاري فرعاً صحيحاً")
    u = User(username=data.username.strip(), full_name=data.full_name.strip(), password_hash=password_hash.hash(data.password), role=data.role, branch_id=data.branch_id if data.role == "branch" else None, active=True)
    db.add(u)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(409, "اسم المستخدم مستخدم أو تعذر الحفظ")
    return {"status": "created"}

@app.patch("/users/{user_id}", dependencies=[Depends(require_admin)])
def update_user(user_id: int, data: UserUpdate, db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "الحساب غير موجود")
    if u.role == "admin":
        raise HTTPException(403, "حساب المدير محمي")
    if data.active is not None: u.active = data.active
    if data.password is not None: u.password_hash = password_hash.hash(data.password)
    db.commit()
    return {"status": "updated"}

@app.get("/")
def home():
    return FileResponse(
        Path(__file__).parent / "static" / "index.html"
    )

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/branches", dependencies=[Depends(require_admin)])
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

@app.get("/branches")
def list_branches(db: Session = Depends(get_db), user: User = Depends(require_reader)):
    return [{"id": x.id, "name": x.name} for x in db.scalars(scoped(select(Branch), Branch, user).order_by(Branch.id))]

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

@app.get("/employees")
def list_employees(db: Session = Depends(get_db), user: User = Depends(require_reader)):
    return [{
        "id": x.id, "employee_number": x.employee_number,
        "full_name": x.full_name, "branch_id": x.branch_id, "active": x.active
    } for x in db.scalars(scoped(select(Employee), Employee, user).order_by(Employee.id))]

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

@app.get("/devices")
def list_devices(db: Session = Depends(get_db), user: User = Depends(require_reader)):
    return [{
        "id": x.id, "device_code": x.device_code, "name": x.name,
        "branch_id": x.branch_id, "model": x.model
    } for x in db.scalars(scoped(select(Device), Device, user).order_by(Device.id))]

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

@app.get("/punches")
def list_punches(db: Session = Depends(get_db), user: User = Depends(require_reader)):
    rows = db.scalars(scoped(select(Punch), Punch, user).order_by(Punch.device_datetime.desc()).limit(500)).all()
    return [{
        "id": p.id, "employee_id": p.employee_id, "device_id": p.device_id,
        "branch_id": p.branch_id, "device_datetime": p.device_datetime,
        "received_at": p.received_at, "punch_type": p.punch_type, "source": p.source
    } for p in rows]

@app.patch("/punches/{punch_id}", dependencies=[Depends(require_editor)])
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
            "pwd": hashlib.sha256(user.password_hash.encode()).hexdigest(),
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


REPORT_HEADERS = ["رقم الموظف", "الاسم", "الفرع", "التاريخ", "الحضور", "الانصراف", "ساعات العمل", "بصمات إضافية"]

def report_rows(db, start_date, end_date, branch_id, search):
    if end_date < start_date or (end_date - start_date).days > 365:
        raise HTTPException(400, "اختاري فترة صحيحة لا تتجاوز 366 يوماً")
    start = datetime.combine(start_date, time.min, RIYADH)
    end = datetime.combine(end_date + timedelta(days=1), time.min, RIYADH)
    # SQLite drops timezone offsets; existing naive timestamps are treated as Riyadh local time.
    sqlite = engine.dialect.name == "sqlite"
    if sqlite:
        start, end = start.replace(tzinfo=None), end.replace(tzinfo=None)
    stmt = select(Punch, Employee, Branch).join(Employee, Punch.employee_id == Employee.id).join(Branch, Punch.branch_id == Branch.id).where(Punch.device_datetime >= start, Punch.device_datetime < end)
    if branch_id is not None:
        stmt = stmt.where(Punch.branch_id == branch_id)
    groups = {}
    for punch, employee, branch in db.execute(stmt.order_by(Punch.device_datetime, Punch.id)):
        if search and search.casefold() not in (employee.full_name + " " + employee.employee_number).casefold():
            continue
        dt = punch.device_datetime
        dt = dt.astimezone(RIYADH) if dt.tzinfo else dt.replace(tzinfo=RIYADH)
        key = (dt.date(), employee.id, branch.id)
        g = groups.setdefault(key, [employee.employee_number, employee.full_name, branch.name, [], [], 0])
        if punch.punch_type == "check_in": g[3].append(dt)
        elif punch.punch_type == "check_out": g[4].append(dt)
        else: g[5] += 1
    rows = []
    for (day, _, _), g in sorted(groups.items()):
        a = min(g[3], default=None)
        b = min(g[4], default=None)
        minutes = int((b-a).total_seconds() // 60) if a and b and b >= a else None
        rows.append([*g[:3], day.isoformat(), a.strftime("%H:%M") if a else "—", b.strftime("%H:%M") if b else "—", f"{minutes//60}:{minutes%60:02d}" if minutes is not None else "—", g[5]])
    return rows

@app.get("/reports/attendance")
def attendance_report(start_date: date, end_date: date, branch_id: int | None = None, search: str = "", db: Session = Depends(get_db), user: User = Depends(require_reader)):
    return {"headers": REPORT_HEADERS, "rows": report_rows(db, start_date, end_date, allowed_branch(user, branch_id), search)}

@app.get("/reports/attendance/excel")
def attendance_excel(start_date: date, end_date: date, branch_id: int | None = None, search: str = "", db: Session = Depends(get_db), user: User = Depends(require_reader)):
    rows = report_rows(db, start_date, end_date, allowed_branch(user, branch_id), search)
    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance"
    ws.sheet_view.rightToLeft = True
    ws.append(REPORT_HEADERS)
    for row in rows:
        ws.append(row)
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str): cell.data_type = "s"
    from openpyxl.styles import Font, PatternFill
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="14283F")
    for col, width in zip("ABCDEFGH", [18, 30, 24, 16, 14, 14, 18, 20]):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return StreamingResponse(output, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="attendance-{start_date}-{end_date}.xlsx"'})
# ZKTeco ADMS - Connection Test

from fastapi import Request
from fastapi.responses import PlainTextResponse


@app.get("/iclock/cdata")
@app.post("/iclock/cdata")
async def adms_cdata(request: Request):
    return PlainTextResponse("TEST ONLY", status_code=503)


@app.get("/iclock/getrequest")
async def adms_getrequest(request: Request):
    return PlainTextResponse("TEST ONLY", status_code=503)


@app.post("/iclock/devicecmd")
async def adms_devicecmd(request: Request):
    return PlainTextResponse("TEST ONLY", status_code=503)
