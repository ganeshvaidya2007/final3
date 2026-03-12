import logging
import random
from datetime import date, timedelta
from io import BytesIO

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Q
from django.core.mail import send_mail
from django.shortcuts import redirect, render
from django.utils import timezone
from django.conf import settings
from django.http import HttpResponse

from .models import AttendanceRecord, LeaveRequest, Product, StaffLeaveRequest, Student, Teacher

User = get_user_model()
logger = logging.getLogger(__name__)

CLASS_OPTIONS = ["CS - 6A", "CS - 6B", "IS - 4A", "EC - 8C", "ME - 2A"]
SUBJECT_OPTIONS = ["Web Technologies", "Data Structures", "Algorithms", "Operating Systems", "ML"]
ADMIN_OTP_SESSION_KEY = "admin_login_otp"
ADMIN_OTP_EMAIL = "ganeshvaidya2007@gmail.com"
ADMIN_OTP_PHONE = "9741321960"


def _build_simple_pdf(lines):
    content_stream = ["BT", "/F1 12 Tf", "50 800 Td"]
    for i, line in enumerate(lines):
        if i > 0:
            content_stream.append("0 -18 Td")
        safe_line = str(line).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content_stream.append(f"({safe_line}) Tj")
    content_stream.append("ET")
    stream_text = "\n".join(content_stream).encode("latin-1", errors="ignore")

    objects = []
    objects.append(b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n")
    objects.append(b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n")
    objects.append(
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
    )
    objects.append(b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n")
    objects.append(
        b"5 0 obj << /Length "
        + str(len(stream_text)).encode("ascii")
        + b" >> stream\n"
        + stream_text
        + b"\nendstream endobj\n"
    )

    output = BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(output.tell())
        output.write(obj)
    xref_pos = output.tell()
    output.write(b"xref\n0 6\n")
    output.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.write(b"trailer << /Size 6 /Root 1 0 R >>\n")
    output.write(b"startxref\n")
    output.write(f"{xref_pos}\n".encode("ascii"))
    output.write(b"%%EOF")
    return output.getvalue()


def _resolve_auth_user(identifier):
    return (
        User.objects.filter(username=identifier).first()
        or User.objects.filter(username__iexact=identifier).first()
        or User.objects.filter(gmail__iexact=identifier).first()
        or User.objects.filter(email__iexact=identifier).first()
    )


def _role_redirect_name(user):
    if user.is_superuser:
        return "admin_dashboard"
    if user.is_staff:
        return "staff_dashboard"
    return "student_dashboard"


def _generate_otp():
    return f"{random.randint(100000, 999999)}"


def _send_admin_otp(otp):
    subject = "Admin login OTP"
    body = (
        "Your admin login OTP is "
        f"{otp}. It expires in 5 minutes.\n\n"
        f"Configured mobile delivery target: {ADMIN_OTP_PHONE}"
    )
    from_email = getattr(settings, "DEFAULT_FROM_EMAIL", None) or "no-reply@example.com"
    email_sent = False

    try:
        send_mail(subject, body, from_email, [ADMIN_OTP_EMAIL], fail_silently=False)
        email_sent = settings.EMAIL_BACKEND != "django.core.mail.backends.console.EmailBackend"
    except Exception as exc:
        logger.warning("Admin OTP email delivery failed: %s", exc)

    # SMS delivery needs a real provider integration. Log the OTP to preserve the flow in development.
    logger.warning("Admin OTP for %s is %s", ADMIN_OTP_PHONE, otp)
    return {
        "email_sent": email_sent,
        "sms_sent": False,
    }


def _begin_admin_otp_challenge(request, user, role, identifier, template_name):
    otp = _generate_otp()
    request.session[ADMIN_OTP_SESSION_KEY] = {
        "user_id": user.id,
        "role": role,
        "identifier": identifier,
        "otp": otp,
        "expires_at": (timezone.now() + timedelta(minutes=5)).timestamp(),
    }
    delivery = _send_admin_otp(otp)
    if delivery["email_sent"] and delivery["sms_sent"]:
        messages.success(request, f"OTP sent to {ADMIN_OTP_EMAIL} and {ADMIN_OTP_PHONE}.")
    elif delivery["email_sent"]:
        messages.warning(request, f"OTP sent to {ADMIN_OTP_EMAIL}. SMS delivery is not configured yet.")
    else:
        messages.warning(
            request,
            "OTP delivery is not fully configured in this project. Use the debug OTP shown below.",
        )
    return render(
        request,
        template_name,
        {
            "selected_role": role,
            "typed_username": identifier,
            "otp_required": True,
            "debug_otp": otp if settings.DEBUG else "",
        },
    )


def _complete_admin_otp_challenge(request, otp_value, template_name):
    challenge = request.session.get(ADMIN_OTP_SESSION_KEY)
    if not challenge:
        messages.error(request, "Your OTP session expired. Please sign in again.")
        return render(request, template_name, {"selected_role": "admin"})

    expires_at = challenge.get("expires_at")
    if not expires_at or timezone.now().timestamp() > float(expires_at):
        request.session.pop(ADMIN_OTP_SESSION_KEY, None)
        messages.error(request, "OTP expired. Please sign in again.")
        return render(request, template_name, {"selected_role": "admin"})

    if otp_value != challenge.get("otp"):
        messages.error(request, "Invalid OTP.")
        return render(
            request,
            template_name,
            {
                "selected_role": challenge.get("role", "admin"),
                "typed_username": challenge.get("identifier", ""),
                "otp_required": True,
                "debug_otp": challenge.get("otp", "") if settings.DEBUG else "",
            },
        )

    user = User.objects.filter(id=challenge.get("user_id")).first()
    request.session.pop(ADMIN_OTP_SESSION_KEY, None)
    if not user:
        messages.error(request, "Admin account not found.")
        return render(request, template_name, {"selected_role": "admin"})

    login(request, user)
    return redirect(_role_redirect_name(user))


def home(request):
    return render(request, "home.html")


def register(request):
    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")

        if User.objects.filter(username=username).exists():
            messages.error(request, "Username already exists")
            return redirect("register")

        User.objects.create_user(
            username=username,
            password=password,
            gmail=f"{username}@example.com",
            phonenumber="0000000000",
        )
        messages.success(request, "Registration successful")
        return redirect("login")

    return render(request, "register.html")


def user_login(request):
    if request.user.is_authenticated:
        return redirect(_role_redirect_name(request.user))

    if request.method == "POST":
        if request.POST.get("step") == "verify_otp":
            return _complete_admin_otp_challenge(
                request,
                request.POST.get("otp", "").strip(),
                "login.html",
            )

        identifier = request.POST.get("username", "").strip()
        password = request.POST.get("password")
        role = request.POST.get("role", "student").lower()

        matched_user = _resolve_auth_user(identifier)
        auth_username = matched_user.username if matched_user else identifier

        user = authenticate(request, username=auth_username, password=password)
        if user is not None:
            role_ok = (
                (role == "admin" and user.is_superuser)
                or (role == "staff" and user.is_staff and not user.is_superuser)
                or (role == "student" and not user.is_staff)
            )
            if not role_ok:
                messages.error(request, f"This account does not have {role.title()} access.")
                return render(request, "login.html", {"selected_role": role, "typed_username": identifier})

            if role == "admin":
                return _begin_admin_otp_challenge(request, user, role, identifier, "login.html")

            login(request, user)
            return redirect(_role_redirect_name(user))

        messages.error(request, "Invalid username or password")
        return render(request, "login.html", {"selected_role": role, "typed_username": identifier})

    return render(request, "login.html", {"selected_role": "admin"})


def student_login(request):
    if request.user.is_authenticated:
        return redirect(_role_redirect_name(request.user))

    if request.method == "POST":
        identifier = request.POST.get("username", "").strip()
        password = request.POST.get("password")

        matched_user = _resolve_auth_user(identifier)
        auth_username = matched_user.username if matched_user else identifier

        user = authenticate(request, username=auth_username, password=password)
        if user is not None and not user.is_staff:
            login(request, user)
            return redirect("student_dashboard")

        if user is not None and user.is_staff:
            messages.error(request, "This account does not have Student access.")
        else:
            messages.error(request, "Invalid username or password")
        return render(request, "student_login.html", {"typed_username": identifier})

    return render(request, "student_login.html")


def user_logout(request):
    logout(request)
    return redirect("login")


def admin_login(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("admin_dashboard")

    if request.method == "POST":
        if request.POST.get("step") == "verify_otp":
            return _complete_admin_otp_challenge(
                request,
                request.POST.get("otp", "").strip(),
                "admin_login.html",
            )

        identifier = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        matched_user = _resolve_auth_user(identifier)
        auth_username = matched_user.username if matched_user else identifier

        user = authenticate(request, username=auth_username, password=password)
        if user is not None and user.is_staff:
            return _begin_admin_otp_challenge(request, user, "admin", identifier, "admin_login.html")

        if user is not None and not user.is_staff:
            messages.error(request, "This account does not have admin access.")
            return render(request, "admin_login.html")

        messages.error(request, "Invalid admin credentials")

    return render(request, "admin_login.html")


def _ensure_demo_data():
    if not Student.objects.exists():
        Student.objects.bulk_create(
            [
                Student(name="Alice Carter", usn="1CS21001", branch="CS", sem=6, sec="A"),
                Student(name="Bob Dawson", usn="1CS21002", branch="CS", sem=6, sec="A"),
                Student(name="Charlie Evans", usn="1CS21003", branch="CS", sem=6, sec="B"),
                Student(name="Diana Foster", usn="1CS21004", branch="IS", sem=4, sec="A"),
                Student(name="Ethan Grant", usn="1CS21005", branch="EC", sem=8, sec="C"),
                Student(name="Fiona Hill", usn="1CS21006", branch="CS", sem=6, sec="A"),
                Student(name="George Ives", usn="1CS21007", branch="ME", sem=2, sec="A"),
                Student(name="Hannah Jones", usn="1CS21008", branch="CS", sem=6, sec="B"),
            ]
        )

    if not Teacher.objects.exists():
        Teacher.objects.bulk_create(
            [
                Teacher(name="Dr. Sarah Smith", email="sarah@college.edu", subject="Data Structures"),
                Teacher(name="Prof. Alan Turing", email="alan@college.edu", subject="Algorithms"),
                Teacher(name="Prof. Grace Hopper", email="grace@college.edu", subject="Operating Systems"),
            ]
        )

    if not AttendanceRecord.objects.exists():
        students = list(Student.objects.all())
        today = timezone.localdate()
        subjects = ["Web Technologies", "ML", "Cloud", "OS", "DSA"]
        for day_offset in range(0, 30):
            attendance_date = today - timedelta(days=day_offset)
            for student in students:
                score = (student.id + attendance_date.day + attendance_date.month) % 10
                is_present = score > 1
                if student.usn in {"1CS21007", "1CS21004"}:
                    is_present = score > 3
                AttendanceRecord.objects.create(
                    student=student,
                    date=attendance_date,
                    class_section=f"{student.branch} - {student.sem}{student.sec}",
                    subject=subjects[day_offset % len(subjects)],
                    is_present=is_present,
                )


def _students_for_class(class_section):
    branch = "CS"
    sem = 6
    sec = "A"
    if " - " in class_section:
        branch, group = class_section.split(" - ", 1)
        sem = int(group[0]) if group and group[0].isdigit() else 6
        sec = group[1] if len(group) > 1 else "A"
    return Student.objects.filter(branch=branch, sem=sem, sec=sec)


def _resolve_teacher_for_user(user):
    emails = [getattr(user, "email", ""), getattr(user, "gmail", "")]
    for value in emails:
        if value:
            teacher = Teacher.objects.filter(email__iexact=value).first()
            if teacher:
                return teacher

    username = getattr(user, "username", "")
    if username:
        teacher = Teacher.objects.filter(email__istartswith=f"{username}@").first()
        if teacher:
            return teacher
        teacher = Teacher.objects.filter(name__icontains=username).first()
        if teacher:
            return teacher

    return None


def _resolve_student_for_user(user, create_if_missing=False):
    student = (
        Student.objects.filter(usn__iexact=user.username).first()
        or Student.objects.filter(name__iexact=user.username).first()
        or Student.objects.filter(name__iexact=getattr(user, "name", "")).first()
    )

    if not student:
        user_emails = [getattr(user, "email", ""), getattr(user, "gmail", "")]
        for email in user_emails:
            if not email or "@" not in email:
                continue
            email_prefix = email.split("@", 1)[0]
            student = Student.objects.filter(usn__iexact=email_prefix).first()
            if student:
                break

    if not student and create_if_missing:
        student = Student.objects.create(
            name=(getattr(user, "name", "") or user.username),
            usn=user.username.upper(),
            branch="CS",
            sem=1,
            sec="A",
        )

    return student


def _student_page_context(user):
    _ensure_demo_data()
    student = _resolve_student_for_user(user, create_if_missing=True)

    records = AttendanceRecord.objects.select_related("student")
    if student:
        records = records.filter(student=student)

    total_classes = records.count()
    present_classes = records.filter(is_present=True).count()
    overall_pct = round((present_classes / total_classes) * 100, 1) if total_classes else 0

    return {
        "student_profile": student,
        "total_classes": total_classes,
        "present_classes": present_classes,
        "overall_pct": overall_pct,
        "recent_attendance": records.order_by("-date", "-id")[:20],
        "leave_requests": LeaveRequest.objects.filter(student=student) if student else LeaveRequest.objects.none(),
        "teacher_options": Teacher.objects.all(),
        "recent_notices": [
            "Mid-term exams start next Monday.",
            "Attendance review meeting on Friday.",
            "Lab submissions close this week.",
        ],
    }


def _staff_page_context(user):
    _ensure_demo_data()
    teacher_profile = _resolve_teacher_for_user(user)
    teacher_leave_requests = LeaveRequest.objects.select_related("student", "teacher")
    if teacher_profile:
        teacher_leave_requests = teacher_leave_requests.filter(teacher=teacher_profile)

    return {
        "teacher_count": Teacher.objects.count(),
        "student_count": Student.objects.count(),
        "attendance_sessions": AttendanceRecord.objects.values("date", "class_section", "subject").distinct().count(),
        "teacher_profile": teacher_profile,
        "teacher_leave_requests": teacher_leave_requests,
        "staff_leave_requests": StaffLeaveRequest.objects.filter(staff_user=user),
    }


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_dashboard(request):
    _ensure_demo_data()
    total_students = Student.objects.count()
    classes_conducted = (
        AttendanceRecord.objects.values("date", "class_section", "subject").distinct().count()
    )
    monthly_attendance = [
        {"month": "Jan", "value": 84},
        {"month": "Feb", "value": 88},
        {"month": "Mar", "value": 82},
        {"month": "Apr", "value": 91},
        {"month": "May", "value": 87},
        {"month": "Jun", "value": 85},
    ]
    recent_records = AttendanceRecord.objects.select_related("student")[:3]
    recent_activity = [
        {"title": f"Attendance marked for {item.class_section}", "time": "recently"}
        for item in recent_records
    ]
    if not recent_activity:
        recent_activity = [
            {"title": "Attendance marked for CS-6A", "time": "10 mins ago"},
            {"title": "New student added", "time": "1 hour ago"},
            {"title": "Monthly report generated", "time": "3 hours ago"},
        ]

    context = {
        "active_page": "dashboard",
        "total_students": total_students,
        "classes_conducted": classes_conducted,
        "avg_attendance": round(sum(item["value"] for item in monthly_attendance) / len(monthly_attendance), 1),
        "classes_today": 3,
        "monthly_attendance": monthly_attendance,
        "recent_activity": recent_activity,
        "department_distribution": {"CS": 32, "IS": 24, "EC": 21, "ME": 23},
    }
    return render(request, "admin_dashboard.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_dashboard(request):
    context = _staff_page_context(request.user)
    context.update(
        {
            "active_page": "dashboard",
            "heading": "Staff Dashboard",
            "subtitle": f"Welcome {request.user.username}. Staff controls are ready.",
            "page_title": "Staff Dashboard",
        }
    )
    return render(request, "staff_dashboard.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_operations(request):
    context = _staff_page_context(request.user)
    context.update(
        {
            "active_page": "operations",
            "heading": "Operations",
            "subtitle": "Quick links for student and attendance management.",
            "page_title": "Staff Operations",
        }
    )
    return render(request, "staff_operations.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_students(request):
    _ensure_demo_data()

    if request.method == "POST":
        action = request.POST.get("action", "save_student")
        if action == "delete_student":
            student_id = request.POST.get("student_id")
            student_obj = Student.objects.filter(id=student_id).first()
            if not student_obj:
                messages.error(request, "Student not found.")
                return redirect("staff_students")

            student_name = student_obj.name
            student_obj.delete()
            messages.success(request, f"Student {student_name} deleted.")
            return redirect("staff_students")

        name = request.POST.get("name", "").strip()
        usn = request.POST.get("usn", "").strip().upper()
        branch = request.POST.get("branch", "CS").strip().upper()
        sem = int(request.POST.get("sem", "1"))
        sec = request.POST.get("sec", "A").strip().upper()
        if name and usn:
            Student.objects.update_or_create(
                usn=usn,
                defaults={"name": name, "branch": branch, "sem": sem, "sec": sec},
            )
            messages.success(request, "Student saved.")
            return redirect("staff_students")

    search = request.GET.get("q", "").strip()
    branch = request.GET.get("branch", "ALL").strip().upper()
    sem = request.GET.get("sem", "ALL").strip().upper()

    students = Student.objects.all()
    if search:
        students = students.filter(Q(name__icontains=search) | Q(usn__icontains=search))
    if branch != "ALL":
        students = students.filter(branch=branch)
    if sem != "ALL" and sem.isdigit():
        students = students.filter(sem=int(sem))

    context = {
        "active_page": "operations",
        "heading": "Students",
        "subtitle": "Manage student records and information.",
        "page_title": "Staff Students",
        "students": students.order_by("name"),
        "search": search,
        "selected_branch": branch,
        "selected_sem": sem,
        "branch_options": ["ALL", "CS", "IS", "EC", "ME"],
        "sem_options": ["ALL", "1", "2", "3", "4", "5", "6", "7", "8"],
    }
    return render(request, "staff_students.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_attendance(request):
    _ensure_demo_data()

    selected_date = request.POST.get("attendance_date") or request.GET.get("date") or str(timezone.localdate())
    selected_class = request.POST.get("class_section") or request.GET.get("class") or "CS - 6A"
    selected_subject = request.POST.get("subject") or request.GET.get("subject") or "Web Technologies"
    students = _students_for_class(selected_class)

    if request.method == "POST" and request.POST.get("action") == "save":
        present_ids = {int(student_id) for student_id in request.POST.getlist("present_students")}
        for student in students:
            status_value = request.POST.get(f"status_{student.id}")
            if status_value in {"P", "A"}:
                is_present = status_value == "P"
            else:
                is_present = student.id in present_ids

            AttendanceRecord.objects.update_or_create(
                student=student,
                date=selected_date,
                subject=selected_subject,
                class_section=selected_class,
                defaults={"is_present": is_present},
            )
        messages.success(request, "Attendance saved successfully.")
        return redirect("staff_attendance")

    status_map = {
        record.student_id: record.is_present
        for record in AttendanceRecord.objects.filter(
            date=selected_date, class_section=selected_class, subject=selected_subject
        )
    }
    student_rows = [{"obj": student, "present": status_map.get(student.id, True)} for student in students]

    context = {
        "active_page": "operations",
        "heading": "Attendance",
        "subtitle": "Select class details and mark student presence.",
        "page_title": "Staff Attendance",
        "class_options": CLASS_OPTIONS,
        "subject_options": SUBJECT_OPTIONS,
        "selected_class": selected_class,
        "selected_subject": selected_subject,
        "selected_date": selected_date,
        "student_rows": student_rows,
    }
    return render(request, "staff_attendance.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_reports(request):
    _ensure_demo_data()
    records = AttendanceRecord.objects.select_related("student")
    total = records.count()
    present = records.filter(is_present=True).count()
    monthly_average = round((present / total) * 100, 1) if total else 0

    student_stats = []
    for student in Student.objects.all():
        student_records = records.filter(student=student)
        total_classes = student_records.count()
        present_classes = student_records.filter(is_present=True).count()
        attendance_pct = round((present_classes / total_classes) * 100, 1) if total_classes else 0
        student_stats.append({"student": student, "attendance_pct": attendance_pct})

    shortage = sorted([s for s in student_stats if s["attendance_pct"] < 75], key=lambda x: x["attendance_pct"])
    critical_attendance = len(shortage)

    class_map = {}
    for record in records:
        class_map.setdefault(record.class_section, {"total": 0, "present": 0})
        class_map[record.class_section]["total"] += 1
        if record.is_present:
            class_map[record.class_section]["present"] += 1

    best_class = "CS-6A"
    best_class_avg = 0
    for class_name, stats in class_map.items():
        avg = round((stats["present"] / stats["total"]) * 100, 1) if stats["total"] else 0
        if avg > best_class_avg:
            best_class_avg = avg
            best_class = class_name

    subject_breakdown = []
    for subject in SUBJECT_OPTIONS:
        subject_total = records.filter(subject=subject).count()
        subject_present = records.filter(subject=subject, is_present=True).count()
        pct = round((subject_present / subject_total) * 100, 1) if subject_total else 0
        subject_breakdown.append({"subject": subject, "value": pct})

    context = {
        "active_page": "operations",
        "heading": "Attendance Reports",
        "subtitle": "View attendance analytics for classes and students.",
        "page_title": "Staff Reports",
        "monthly_average": monthly_average,
        "critical_attendance": critical_attendance,
        "best_class": best_class,
        "best_class_avg": best_class_avg,
        "subject_breakdown": subject_breakdown,
        "shortage": shortage[:5],
    }
    return render(request, "staff_reports.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_student_leave(request):
    context = _staff_page_context(request.user)
    context.update(
        {
            "active_page": "student_leave",
            "heading": "Student Leave",
            "subtitle": "Approve or reject student leave requests.",
            "page_title": "Staff Student Leave",
        }
    )

    if request.method == "POST":
        action = request.POST.get("action")
        if action in {"approve_leave", "reject_leave"}:
            leave_id = request.POST.get("leave_id")
            leave_obj = LeaveRequest.objects.select_related("teacher").filter(id=leave_id).first()
            if not leave_obj:
                messages.error(request, "Leave request not found.")
                return redirect("staff_student_leave")
            if context["teacher_profile"] and leave_obj.teacher_id != context["teacher_profile"].id:
                messages.error(request, "You can only manage leave requests assigned to you.")
                return redirect("staff_student_leave")

            leave_obj.status = "approved" if action == "approve_leave" else "rejected"
            leave_obj.save(update_fields=["status"])
            messages.success(request, "Student leave request updated.")
            return redirect("staff_student_leave")

    return render(request, "staff_student_leave.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_apply_leave(request):
    context = _staff_page_context(request.user)
    context.update(
        {
            "active_page": "apply_leave",
            "heading": "Apply Leave",
            "subtitle": "Send your leave request to admin.",
            "page_title": "Staff Apply Leave",
        }
    )

    if request.method == "POST":
        start_date = request.POST.get("start_date")
        end_date = request.POST.get("end_date")
        reason = request.POST.get("reason", "").strip()
        if not start_date or not end_date or not reason:
            messages.error(request, "Please fill all staff leave fields.")
            return redirect("staff_apply_leave")
        if end_date < start_date:
            messages.error(request, "End date cannot be earlier than start date.")
            return redirect("staff_apply_leave")

        StaffLeaveRequest.objects.create(
            staff_user=request.user,
            start_date=start_date,
            end_date=end_date,
            reason=reason,
        )
        messages.success(request, "Leave request sent to admin.")
        return redirect("staff_leave_status")

    return render(request, "staff_apply_leave.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: u.is_staff and not u.is_superuser, login_url="login")
def staff_leave_status(request):
    context = _staff_page_context(request.user)
    context.update(
        {
            "active_page": "leave_status",
            "heading": "Leave Status",
            "subtitle": "Track your submitted leave requests.",
            "page_title": "Staff Leave Status",
        }
    )
    return render(request, "staff_leave_status.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: not u.is_staff, login_url="login")
def student_dashboard(request):
    context = _student_page_context(request.user)
    context.update(
        {
            "active_page": "dashboard",
            "heading": "Student Dashboard",
            "subtitle": f"Welcome {request.user.username}. Your overview is here.",
            "page_title": "Student Dashboard",
        }
    )
    return render(request, "student_dashboard.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: not u.is_staff, login_url="login")
def student_attendance(request):
    context = _student_page_context(request.user)
    context.update(
        {
            "active_page": "attendance",
            "heading": "Attendance",
            "subtitle": "View your class-wise attendance records.",
            "page_title": "Student Attendance",
        }
    )
    return render(request, "student_attendance.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: not u.is_staff, login_url="login")
def student_apply_leave(request):
    context = _student_page_context(request.user)
    context.update(
        {
            "active_page": "apply_leave",
            "heading": "Apply Leave",
            "subtitle": "Submit a leave request to your staff.",
            "page_title": "Apply Leave",
        }
    )

    if request.method == "POST":
        student = context["student_profile"]
        if not student:
            messages.error(request, "No student profile linked to this account.")
            return redirect("student_apply_leave")

        start_date = request.POST.get("start_date")
        end_date = request.POST.get("end_date")
        teacher_id = request.POST.get("teacher_id")
        reason = request.POST.get("reason", "").strip()

        if not start_date or not end_date or not reason or not teacher_id:
            messages.error(request, "Please fill all leave request fields.")
            return redirect("student_apply_leave")

        if end_date < start_date:
            messages.error(request, "End date cannot be earlier than start date.")
            return redirect("student_apply_leave")

        selected_teacher = Teacher.objects.filter(id=teacher_id).first()
        if not selected_teacher:
            messages.error(request, "Selected teacher is invalid.")
            return redirect("student_apply_leave")

        LeaveRequest.objects.create(
            student=student,
            teacher=selected_teacher,
            start_date=start_date,
            end_date=end_date,
            reason=reason,
        )
        messages.success(request, "Leave request submitted to staff for approval.")
        return redirect("student_leave_status")

    return render(request, "student_apply_leave.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: not u.is_staff, login_url="login")
def student_leave_status(request):
    context = _student_page_context(request.user)
    context.update(
        {
            "active_page": "leave_status",
            "heading": "Leave Status",
            "subtitle": "Track approval status for your leave requests.",
            "page_title": "Leave Status",
        }
    )
    return render(request, "student_leave_status.html", context)


@login_required(login_url="login")
@user_passes_test(lambda u: not u.is_staff, login_url="login")
def student_export_pdf(request):
    _ensure_demo_data()
    student = _resolve_student_for_user(request.user, create_if_missing=True)
    if not student:
        messages.error(request, "No student profile linked to this account.")
        return redirect("student_dashboard")

    today = timezone.localdate()
    date_from_raw = request.GET.get("date_from", "")
    date_to_raw = request.GET.get("date_to", "")

    try:
        date_from = date.fromisoformat(date_from_raw) if date_from_raw else today - timedelta(days=30)
        date_to = date.fromisoformat(date_to_raw) if date_to_raw else today
    except ValueError:
        messages.error(request, "Invalid date format. Please select valid dates.")
        return redirect("student_dashboard")

    if date_to < date_from:
        messages.error(request, "End date cannot be earlier than start date.")
        return redirect("student_dashboard")

    records = AttendanceRecord.objects.filter(
        student=student,
        date__gte=date_from,
        date__lte=date_to,
    ).order_by("date", "subject")

    total = records.count()
    present = records.filter(is_present=True).count()
    pct = round((present / total) * 100, 1) if total else 0

    lines = [
        "Student Attendance Report",
        f"Generated on: {timezone.localtime().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Student: {student.name} ({student.usn})",
        f"Date Range: {date_from} to {date_to}",
        f"Total Classes: {total}",
        f"Present: {present}",
        f"Attendance %: {pct}",
        "",
        "Date | Subject | Class | Status",
    ]
    for row in records:
        status = "P" if row.is_present else "A"
        lines.append(f"{row.date} | {row.subject} | {row.class_section} | {status}")

    pdf_bytes = _build_simple_pdf(lines)
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="attendance_{student.usn}_{date_from}_{date_to}.pdf"'
    return response


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_students(request):
    _ensure_demo_data()

    if request.method == "POST":
        action = request.POST.get("action", "save_student")
        if action == "delete_student":
            student_id = request.POST.get("student_id")
            student_obj = Student.objects.filter(id=student_id).first()
            if not student_obj:
                messages.error(request, "Student not found.")
                return redirect("admin_students")

            student_name = student_obj.name
            student_obj.delete()
            messages.success(request, f"Student {student_name} deleted.")
            return redirect("admin_students")

        name = request.POST.get("name", "").strip()
        usn = request.POST.get("usn", "").strip().upper()
        branch = request.POST.get("branch", "CS").strip().upper()
        sem = int(request.POST.get("sem", "1"))
        sec = request.POST.get("sec", "A").strip().upper()
        if name and usn:
            Student.objects.update_or_create(
                usn=usn,
                defaults={"name": name, "branch": branch, "sem": sem, "sec": sec},
            )
            messages.success(request, "Student saved.")
            return redirect("admin_students")

    search = request.GET.get("q", "").strip()
    branch = request.GET.get("branch", "ALL").strip().upper()
    sem = request.GET.get("sem", "ALL").strip().upper()

    students = Student.objects.all()
    if search:
        students = students.filter(Q(name__icontains=search) | Q(usn__icontains=search))
    if branch != "ALL":
        students = students.filter(branch=branch)
    if sem != "ALL" and sem.isdigit():
        students = students.filter(sem=int(sem))

    context = {
        "active_page": "students",
        "students": students.order_by("name"),
        "search": search,
        "selected_branch": branch,
        "selected_sem": sem,
        "branch_options": ["ALL", "CS", "IS", "EC", "ME"],
        "sem_options": ["ALL", "1", "2", "3", "4", "5", "6", "7", "8"],
    }
    return render(request, "admin_students.html", context)


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_attendance(request):
    _ensure_demo_data()

    selected_date = request.POST.get("attendance_date") or request.GET.get("date") or str(timezone.localdate())
    selected_class = request.POST.get("class_section") or request.GET.get("class") or "CS - 6A"
    selected_subject = request.POST.get("subject") or request.GET.get("subject") or "Web Technologies"

    students = _students_for_class(selected_class)

    if request.method == "POST" and request.POST.get("action") == "save":
        present_ids = {int(student_id) for student_id in request.POST.getlist("present_students")}
        for student in students:
            status_value = request.POST.get(f"status_{student.id}")
            if status_value in {"P", "A"}:
                is_present = status_value == "P"
            else:
                # Backward compatibility with older checkbox-based form.
                is_present = student.id in present_ids

            AttendanceRecord.objects.update_or_create(
                student=student,
                date=selected_date,
                subject=selected_subject,
                class_section=selected_class,
                defaults={"is_present": is_present},
            )
        messages.success(request, "Attendance saved successfully.")
        return redirect("admin_attendance")

    status_map = {
        record.student_id: record.is_present
        for record in AttendanceRecord.objects.filter(
            date=selected_date, class_section=selected_class, subject=selected_subject
        )
    }
    student_rows = [{"obj": student, "present": status_map.get(student.id, True)} for student in students]

    context = {
        "active_page": "attendance",
        "class_options": CLASS_OPTIONS,
        "subject_options": SUBJECT_OPTIONS,
        "selected_class": selected_class,
        "selected_subject": selected_subject,
        "selected_date": selected_date,
        "student_rows": student_rows,
    }
    return render(request, "admin_attendance.html", context)


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_teachers(request):
    _ensure_demo_data()
    if request.method == "POST":
        action = request.POST.get("action", "save_teacher")

        if action == "delete_teacher":
            teacher_id = request.POST.get("teacher_id")
            teacher_obj = Teacher.objects.filter(id=teacher_id).first()
            if not teacher_obj:
                messages.error(request, "Teacher not found.")
                return redirect("admin_teachers")

            teacher_name = teacher_obj.name
            teacher_obj.delete()
            messages.success(request, f"Teacher {teacher_name} removed.")
            return redirect("admin_teachers")

        name = request.POST.get("name", "").strip()
        email = request.POST.get("email", "").strip().lower()
        subject = request.POST.get("subject", "").strip()
        teacher_id = request.POST.get("teacher_id", "").strip()

        if name and email and subject:
            if teacher_id:
                teacher_obj = Teacher.objects.filter(id=teacher_id).first()
                if not teacher_obj:
                    messages.error(request, "Teacher not found for update.")
                    return redirect("admin_teachers")

                email_taken = Teacher.objects.filter(email=email).exclude(id=teacher_obj.id).exists()
                if email_taken:
                    messages.error(request, "Another teacher already uses this email.")
                    return redirect("admin_teachers")

                teacher_obj.name = name
                teacher_obj.email = email
                teacher_obj.subject = subject
                teacher_obj.save(update_fields=["name", "email", "subject"])
                messages.success(request, "Teacher updated.")
                return redirect("admin_teachers")

            Teacher.objects.update_or_create(email=email, defaults={"name": name, "subject": subject})
            messages.success(request, "Teacher saved.")
            return redirect("admin_teachers")

    context = {"active_page": "teachers", "teachers": Teacher.objects.all()}
    return render(request, "admin_teachers.html", context)


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_reports(request):
    _ensure_demo_data()
    records = AttendanceRecord.objects.select_related("student")
    total = records.count()
    present = records.filter(is_present=True).count()
    monthly_average = round((present / total) * 100, 1) if total else 0

    student_stats = []
    for student in Student.objects.all():
        student_records = records.filter(student=student)
        total_classes = student_records.count()
        present_classes = student_records.filter(is_present=True).count()
        attendance_pct = round((present_classes / total_classes) * 100, 1) if total_classes else 0
        student_stats.append({"student": student, "attendance_pct": attendance_pct})

    shortage = sorted([s for s in student_stats if s["attendance_pct"] < 75], key=lambda x: x["attendance_pct"])
    critical_attendance = len(shortage)

    class_map = {}
    for record in records:
        class_map.setdefault(record.class_section, {"total": 0, "present": 0})
        class_map[record.class_section]["total"] += 1
        if record.is_present:
            class_map[record.class_section]["present"] += 1

    best_class = "CS-6A"
    best_class_avg = 0
    for class_name, stats in class_map.items():
        avg = round((stats["present"] / stats["total"]) * 100, 1) if stats["total"] else 0
        if avg > best_class_avg:
            best_class_avg = avg
            best_class = class_name

    subject_breakdown = []
    for subject in SUBJECT_OPTIONS:
        subject_total = records.filter(subject=subject).count()
        subject_present = records.filter(subject=subject, is_present=True).count()
        pct = round((subject_present / subject_total) * 100, 1) if subject_total else 0
        subject_breakdown.append({"subject": subject, "value": pct})

    context = {
        "active_page": "reports",
        "monthly_average": monthly_average,
        "critical_attendance": critical_attendance,
        "best_class": best_class,
        "best_class_avg": best_class_avg,
        "subject_breakdown": subject_breakdown,
        "shortage": shortage[:5],
    }
    return render(request, "admin_reports.html", context)


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_reports_pdf(request):
    _ensure_demo_data()
    records = AttendanceRecord.objects.select_related("student")
    total = records.count()
    present = records.filter(is_present=True).count()
    monthly_average = round((present / total) * 100, 1) if total else 0

    student_stats = []
    for student in Student.objects.all():
        student_records = records.filter(student=student)
        total_classes = student_records.count()
        present_classes = student_records.filter(is_present=True).count()
        attendance_pct = round((present_classes / total_classes) * 100, 1) if total_classes else 0
        student_stats.append({"student": student, "attendance_pct": attendance_pct})

    shortage = sorted([s for s in student_stats if s["attendance_pct"] < 75], key=lambda x: x["attendance_pct"])
    critical_attendance = len(shortage)

    class_map = {}
    for record in records:
        class_map.setdefault(record.class_section, {"total": 0, "present": 0})
        class_map[record.class_section]["total"] += 1
        if record.is_present:
            class_map[record.class_section]["present"] += 1

    best_class = "CS-6A"
    best_class_avg = 0
    for class_name, stats in class_map.items():
        avg = round((stats["present"] / stats["total"]) * 100, 1) if stats["total"] else 0
        if avg > best_class_avg:
            best_class_avg = avg
            best_class = class_name

    lines = [
        "Admin Attendance Report",
        f"Generated on: {timezone.localtime().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        f"Monthly Average: {monthly_average}%",
        f"Critical Attendance Count (<75%): {critical_attendance}",
        f"Best Class: {best_class} ({best_class_avg}%)",
        "",
        "Shortage List (Top 20):",
        "Name | USN | Attendance%",
    ]
    for item in shortage[:20]:
        lines.append(f"{item['student'].name} | {item['student'].usn} | {item['attendance_pct']}%")

    pdf_bytes = _build_simple_pdf(lines)
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="admin_reports_summary.pdf"'
    return response


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_leave(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action in {"approve_staff_leave", "reject_staff_leave"}:
            staff_leave_id = request.POST.get("staff_leave_id")
            staff_leave_obj = StaffLeaveRequest.objects.filter(id=staff_leave_id).first()
            if staff_leave_obj:
                staff_leave_obj.status = "approved" if action == "approve_staff_leave" else "rejected"
                staff_leave_obj.save(update_fields=["status"])
                messages.success(request, "Staff leave request updated.")
        return redirect("admin_leave")

    staff_leave_requests = StaffLeaveRequest.objects.select_related("staff_user")
    context = {
        "active_page": "leave",
        "staff_leave_requests": staff_leave_requests,
    }
    return render(request, "admin_leave.html", context)


@login_required(login_url="admin_login")
@user_passes_test(lambda u: u.is_staff, login_url="admin_login")
def admin_export_pdf(request):
    _ensure_demo_data()
    records = AttendanceRecord.objects.select_related("student")
    total_students = Student.objects.count()
    classes_conducted = records.values("date", "class_section", "subject").distinct().count()
    total_records = records.count()
    present_records = records.filter(is_present=True).count()
    attendance_pct = round((present_records / total_records) * 100, 1) if total_records else 0

    # Lightweight single-page PDF bytes (no external dependency required).
    lines = [
        "Attendance Summary Report",
        f"Generated on: {timezone.localtime().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        f"Total Students: {total_students}",
        f"Classes Conducted: {classes_conducted}",
        f"Overall Attendance: {attendance_pct}%",
    ]

    content_stream = ["BT", "/F1 14 Tf", "50 780 Td"]
    for i, line in enumerate(lines):
        if i > 0:
            content_stream.append("0 -22 Td")
        safe_line = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content_stream.append(f"({safe_line}) Tj")
    content_stream.append("ET")
    stream_text = "\n".join(content_stream).encode("latin-1")

    objects = []
    objects.append(b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n")
    objects.append(b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n")
    objects.append(
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
    )
    objects.append(b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n")
    objects.append(
        b"5 0 obj << /Length "
        + str(len(stream_text)).encode("ascii")
        + b" >> stream\n"
        + stream_text
        + b"\nendstream endobj\n"
    )

    output = BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(output.tell())
        output.write(obj)
    xref_pos = output.tell()
    output.write(b"xref\n0 6\n")
    output.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.write(b"trailer << /Size 6 /Root 1 0 R >>\n")
    output.write(b"startxref\n")
    output.write(f"{xref_pos}\n".encode("ascii"))
    output.write(b"%%EOF")

    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="attendance_summary.pdf"'
    return response


@login_required(login_url="admin_login")
def admin_logout(request):
    logout(request)
    return redirect("admin_login")
