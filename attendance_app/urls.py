from django.urls import path
from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("register/", views.register, name="register"),
    path("login/", views.user_login, name="login"),
    path("student-login/", views.student_login, name="student_login"),
    path("logout/", views.user_logout, name="logout"),
    path("staff-dashboard/", views.staff_dashboard, name="staff_dashboard"),
    path("staff-operations/", views.staff_operations, name="staff_operations"),
    path("staff-students/", views.staff_students, name="staff_students"),
    path("staff-attendance/", views.staff_attendance, name="staff_attendance"),
    path("staff-reports/", views.staff_reports, name="staff_reports"),
    path("staff-student-leave/", views.staff_student_leave, name="staff_student_leave"),
    path("staff-apply-leave/", views.staff_apply_leave, name="staff_apply_leave"),
    path("staff-leave-status/", views.staff_leave_status, name="staff_leave_status"),
    path("student/", views.student_dashboard, name="student"),
    path("students/", views.student_dashboard, name="students"),
    path("student-dashboard/", views.student_dashboard, name="student_dashboard"),
    path("student-attendance/", views.student_attendance, name="student_attendance"),
    path("student-export-pdf/", views.student_export_pdf, name="student_export_pdf"),
    path("student-apply-leave/", views.student_apply_leave, name="student_apply_leave"),
    path("student-leave-status/", views.student_leave_status, name="student_leave_status"),
    
    # ADMIN
    path("admin-login/", views.admin_login, name="admin_login"),
    path("admin-dashboard/", views.admin_dashboard, name="admin_dashboard"),
    path("admin-students/", views.admin_students, name="admin_students"),
    path("admin-attendance/", views.admin_attendance, name="admin_attendance"),
    path("admin-teachers/", views.admin_teachers, name="admin_teachers"),
    path("admin-reports/", views.admin_reports, name="admin_reports"),
    path("admin-reports-pdf/", views.admin_reports_pdf, name="admin_reports_pdf"),
    path("admin-leave/", views.admin_leave, name="admin_leave"),
    path("admin-export-pdf/", views.admin_export_pdf, name="admin_export_pdf"),
    path("admin-logout/", views.admin_logout, name="admin_logout"),
]
