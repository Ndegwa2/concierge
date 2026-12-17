from flask import Blueprint, request, jsonify, Response
from flask_jwt_extended import jwt_required
from app import db, limiter
from app.services.auth.models import User
from app.services.employees.models import Employee, EmployeeDocument, EmployeeTimeLog, TimeOffRequest, IssueReport
from app.services.appointments.models import Appointment, Assignment
from app.services.catalog.models import Service
from app.utils.decorators import admin_required, employee_required, role_required, get_current_user
from app.utils.cache import cache_get, cache_set, cache_delete, cache_delete_pattern, safe_cache_segment, REDIS_SHORT_TTL, REDIS_LONG_TTL
from .service import (
    register_employee as svc_register_employee,
    get_all_employees_query,
    get_employee_by_id,
    update_employee as svc_update_employee,
    deactivate_employee as svc_deactivate_employee,
    update_employee_status as svc_update_employee_status,
    upload_employee_document as svc_upload_employee_document,
    get_employee_documents_query,
    delete_employee_document as svc_delete_employee_document,
    export_employees_csv_query,
    update_employee_account_status as svc_update_employee_account_status,
    get_departments_query,
    get_managers_query,
    assign_employee_to_appointment as svc_assign_employee_to_appointment,
    get_employee_dashboard,
    get_my_assignments_query,
    update_assignment_status as svc_update_assignment_status,
    get_my_schedule_query,
    get_my_profile,
    update_my_profile as svc_update_my_profile,
    clock_in_out as svc_clock_in_out,
    get_time_logs_query,
    request_time_off as svc_request_time_off,
    get_time_off_requests_query,
    get_pending_time_off_requests as svc_get_pending_time_off_requests,
    decide_time_off_request as svc_decide_time_off_request,
    report_issue as svc_report_issue,
    get_issue_reports_query,
    download_employee_document_file,
)
from datetime import datetime, timezone, timedelta
from io import StringIO
import csv
import os


import logging
logger = logging.getLogger(__name__)
employees_bp = Blueprint('employees', __name__)


@employees_bp.route('/admin/employees', methods=['POST'])
@jwt_required()
@admin_required
@limiter.limit("20 per minute")
def register_employee():
    try:
        data = request.get_json()
        employee = svc_register_employee(data)

        cache_delete_pattern("employees:*")

        return jsonify({
            'success': True,
            'message': 'Employee registered successfully',
            'data': {
                'user': employee.user.to_dict(include_employee=True),
                'employee_id': employee.employee_id
            }
        }), 201
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to register employee',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees', methods=['GET'])
@jwt_required()
@admin_required
def get_all_employees():
    try:
        status = request.args.get('status')
        location = request.args.get('location')
        search = request.args.get('search')
        department = request.args.get('department')

        cache_key = f"employees:all:{safe_cache_segment(status or 'all')}:{safe_cache_segment(location or 'all')}:{safe_cache_segment(search or 'all')}:{safe_cache_segment(department or 'all')}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        employees = get_all_employees_query(status, location, search, department)

        result = {
            'success': True,
            'data': {
                'employees': [
                    {
                        'user': emp.user.to_dict(),
                        'employee': emp.to_dict()
                    } for emp in employees
                ],
                'count': len(employees)
            }
        }

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get employees',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>', methods=['GET'])
@jwt_required()
@admin_required
def get_employee(employee_id):
    try:
        cache_key = f"employees:{employee_id}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        employee = get_employee_by_id(employee_id)

        result = {
            'success': True,
            'data': {
                'user': employee.user.to_dict(include_employee=True),
                'employee': employee.to_dict()
            }
        }

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get employee',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>', methods=['PUT'])
@jwt_required()
@admin_required
def update_employee(employee_id):
    try:
        data = request.get_json()
        user = svc_update_employee(employee_id, data)

        cache_delete_pattern("employees:*")
        
        return jsonify({
            'success': True,
            'message': 'Employee updated successfully',
            'data': {
                'user': user.to_dict(include_employee=True)
            }
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to update employee',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>', methods=['DELETE'])
@jwt_required()
@admin_required
def deactivate_employee(employee_id):
    try:
        svc_deactivate_employee(employee_id)

        cache_delete_pattern("employees:*")
        
        return jsonify({
            'success': True,
            'message': 'Employee deactivated successfully'
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to deactivate employee',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>/status', methods=['PUT'])
@jwt_required()
@admin_required
@limiter.limit("20 per minute")
def update_employee_status(employee_id):
    try:
        data = request.get_json()
        employee = svc_update_employee_status(employee_id, data)

        cache_delete_pattern("employees:*")
        
        return jsonify({
            'success': True,
            'message': 'Employee status updated',
            'data': {
                'status': employee.status
            }
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to update status',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>/documents', methods=['POST'])
@jwt_required()
@admin_required
@limiter.limit("20 per minute")
def upload_employee_document(employee_id):
    try:
        file = request.files['file']
        doc_type = request.form.get('doc_type', 'other')
        document_name = request.form.get('document_name', file.filename)
        is_verified = request.form.get('is_verified', 'false').lower() == 'true'
        
        document = svc_upload_employee_document(employee_id, file, doc_type, document_name, is_verified)

        cache_delete_pattern("employees:*")
        
        return jsonify({
            'success': True,
            'message': 'Document uploaded successfully',
            'data': {
                'document': document.to_dict()
            }
        }), 201
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to upload document',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>/documents', methods=['GET'])
@jwt_required()
@admin_required
def get_employee_documents(employee_id):
    try:
        documents = get_employee_documents_query(employee_id)
        
        return jsonify({
            'success': True,
            'data': {
                'documents': [doc.to_dict() for doc in documents],
                'count': len(documents)
            }
        }), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get documents',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>/documents/<int:doc_id>', methods=['DELETE'])
@jwt_required()
@admin_required
def delete_employee_document(employee_id, doc_id):
    try:
        svc_delete_employee_document(employee_id, doc_id)
        
        return jsonify({
            'success': True,
            'message': 'Document deleted successfully'
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to delete document',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/export/csv', methods=['GET'])
@jwt_required()
@admin_required
def export_employees_csv():
    try:
        status = request.args.get('status')
        location = request.args.get('location')
        search = request.args.get('search')
        department = request.args.get('department')
        
        employees = export_employees_csv_query(status, location, search, department)
        
        output = StringIO()
        writer = csv.writer(output)
        
        writer.writerow([
            'Employee ID', 'Name', 'Email', 'Phone', 'Address',
            'Location', 'Department', 'Title', 'Employment Type',
            'Start Date', 'Status', 'Account Status', 'Rating',
            'Total Services', 'Base Salary', 'Hourly Rate',
            'Pay Frequency', 'Bank Name', 'Health Plan Tier'
        ])
        
        for emp in employees:
            user = emp.user
            writer.writerow([
                emp.employee_id,
                user.name,
                user.email,
                user.phone or '',
                user.address or '',
                emp.location or '',
                emp.department or '',
                emp.title or '',
                emp.employment_type or '',
                emp.start_date.strftime('%Y-%m-%d') if emp.start_date else '',
                emp.status or '',
                emp.account_status or '',
                emp.rating or 0,
                emp.total_services or 0,
                emp.base_salary or '',
                emp.hourly_rate or '',
                emp.pay_frequency or '',
                emp.bank_name or '',
                emp.health_plan_tier or ''
            ])
        
        csv_data = output.getvalue()
        
        return Response(
            csv_data,
            mimetype='text/csv',
            headers={
                'Content-Disposition': f'attachment; filename=employees_export_{datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")}.csv'
            }
        )
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to export employees',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/<int:employee_id>/account-status', methods=['PUT'])
@jwt_required()
@admin_required
@limiter.limit("20 per minute")
def update_employee_account_status(employee_id):
    try:
        data = request.get_json()
        employee = svc_update_employee_account_status(employee_id, data)

        cache_delete_pattern("employees:*")
        
        return jsonify({
            'success': True,
            'message': 'Employee account status updated',
            'data': {
                'account_status': employee.account_status
            }
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to update account status',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/employees/documents/<int:document_id>/download', methods=['GET'])
@jwt_required()
@admin_required
def download_employee_document(document_id):
    try:
        file_path = download_employee_document_file(document_id)
        
        from flask import send_file
        document = EmployeeDocument.query.get(document_id)
        return send_file(
            file_path,
            as_attachment=True,
            download_name=document.file_name or document.document_name
        )

    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to download document',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/departments', methods=['GET'])
@jwt_required()
@admin_required
def get_departments():
    try:
        cache_key = "employees:departments"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        departments = get_departments_query()

        result = {
            'success': True,
            'data': {
                'departments': departments
            }
        }

        cache_set(cache_key, result, REDIS_LONG_TTL)

        return jsonify(result), 200
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get departments',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/managers', methods=['GET'])
@jwt_required()
@admin_required
def get_managers():
    try:
        cache_key = "employees:managers"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        managers = get_managers_query()

        if not managers:
            result = {
                'success': True,
                'data': {
                    'managers': [],
                    'message': 'No managers configured. Set employee titles to Manager/Supervisor to populate.'
                }
            }
        else:
            result = {
                'success': True,
                'data': {
                    'managers': managers
                }
            }

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200

    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get managers',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/appointments/<int:appointment_id>/assign', methods=['POST'])
@jwt_required()
@admin_required
def assign_employee_to_appointment(appointment_id):
    try:
        assignment = svc_assign_employee_to_appointment(appointment_id)
        
        return jsonify({
            'success': True,
            'message': 'Employee assigned successfully',
            'data': {
                'assignment': assignment.to_dict()
            }
        }), 201
        
    except ValueError as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        message = str(e)
        if message == 'Appointment not found':
            status = 404
            message = 'Resource not found'
        elif message == 'Employee not found':
            status = 404
            message = 'Resource not found'
        elif message == 'employee_id is required':
            status = 400
            message = 'Missing required fields'
        elif message == 'Employee is not available for assignment':
            status = 422
        elif message.startswith('Cannot reassign'):
            # In-progress job: cannot be hijacked by another employee.
            status = 409
        else:
            status = 409
            message = str(e) or 'An unexpected error occurred during assignment'
        return jsonify({
            'success': False,
            'message': message,
            'error': message
        }), status
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to assign employee',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/dashboard', methods=['GET'])
@jwt_required()
@employee_required
def employee_dashboard():
    try:
        current_user = get_current_user()
        cache_key = f"employee:dashboard:{current_user['id']}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        result = get_employee_dashboard(current_user)

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get dashboard data',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/assignments', methods=['GET'])
@jwt_required()
@employee_required
def get_my_assignments():
    try:
        current_user = get_current_user()
        
        cache_key = f"employee:assignments:{current_user['id']}:{safe_cache_segment(request.args.get('status') or 'all')}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        assignments = get_my_assignments_query(current_user)
        
        result = {
            'success': True,
            'data': {
                'assignments': assignments,
                'count': len(assignments)
            }
        }

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get assignments',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/assignments/<int:assignment_id>', methods=['PUT'])
@jwt_required()
@employee_required
def update_assignment_status(assignment_id):
    try:
        current_user = get_current_user()
        data = request.get_json()

        assignment = svc_update_assignment_status(assignment_id, current_user, data)

        cache_delete_pattern(f"employee:assignments:{current_user['id']}:*")
        cache_delete_pattern(f"employee:dashboard:{current_user['id']}")
        cache_delete_pattern("admin:dashboard:*")
        cache_delete_pattern("appointments:*")

        return jsonify({
            'success': True,
            'message': 'Assignment status updated',
            'data': {
                'assignment': assignment.to_dict()
            }
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to update assignment',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/pos/checkout', methods=['POST'])
@jwt_required()
@employee_required
@limiter.limit("10 per minute")
def pos_checkout():
    """Employee-side POS checkout. Creates an invoice in
    'pending_verification' state linked to the employee's assignment and
    the appointment's customer. The customer is is email is NOT
    sent at this stage — an admin must verify and send.
    """
    try:
        current_user = get_current_user()
        data = request.get_json(silent=True) or {}

        from app.services.admin.service import create_pos_checkout as svc_pos_checkout
        from app.services.employees.models import Employee
        from app.services.appointments.models import Assignment
        from app.services.fleets.models import Invoice
        from app.services.auth.models import User

        employee = Employee.query.filter_by(user_id=current_user['id']).first()
        if not employee:
            return jsonify({'success': False, 'message': 'Employee profile not found'}), 400

        assignment_id = data.get('assignment_id')
        if not assignment_id:
            return jsonify({'success': False, 'message': 'assignment_id is required'}), 400

        assignment = Assignment.query.get(assignment_id)
        if not assignment or assignment.employee_id != employee.id:
            return jsonify({'success': False, 'message': 'Assignment not found or not assigned to you'}), 403

        appointment = assignment.appointment
        customer = User.query.get(appointment.user_id) if appointment else None

        if not customer:
            return jsonify({
                'success': False,
                'message': 'Cannot bill this assignment — appointment has no customer'
            }), 400

        existing_pending = Invoice.query.filter_by(
            appointment_id=appointment.id,
            status='pending_verification',
            processed_by_user_id=current_user['id'],
        ).first()
        if existing_pending:
            return jsonify({
                'success': False,
                'message': 'A pending invoice already exists for this assignment',
                'data': {'invoice': existing_pending.to_dict()},
            }), 409

        customer_email = customer.email or data.get('customer_email')
        customer_name = customer.name or data.get('customer_name', 'Customer')
        customer_phone = customer.phone or data.get('customer_phone')

        forwarded = {
            **data,
            'customer_email': customer_email,
            'customer_name': customer_name,
            'customer_phone': customer_phone,
        }

        invoice = svc_pos_checkout(
            forwarded,
            processed_by_user_id=current_user['id'],
            appointment_id=appointment.id,
            customer_user_id=customer.id,
            send_email_to_customer=False,
        )

        cache_delete_pattern(f"employee:assignments:{current_user['id']}:*")
        cache_delete_pattern("admin:dashboard:*")
        cache_delete_pattern("appointments:*")

        return jsonify({
            'success': True,
            'message': 'Invoice created — awaiting admin verification',
            'data': {'invoice': invoice.to_dict()},
        }), 201

    except ValueError as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': str(e)}), 400
    except Exception as e:
        db.session.rollback()
        logger.error('Employee POS checkout failed: %s', e, exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to complete checkout',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/schedule', methods=['GET'])
@jwt_required()
@employee_required
def get_my_schedule():
    try:
        current_user = get_current_user()

        start_date = request.args.get('start_date')
        end_date = request.args.get('end_date')

        cache_key = f"employee:schedule:{current_user['id']}:{safe_cache_segment(start_date or 'any')}:{safe_cache_segment(end_date or 'any')}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        schedule = get_my_schedule_query(current_user, start_date, end_date)

        result = {
            'success': True,
            'data': {
                'schedule': schedule,
                'employee': get_my_profile(current_user)
            }
        }

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get schedule',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/profile', methods=['GET'])
@jwt_required()
@employee_required
def my_profile():
    try:
        current_user = get_current_user()
        employee = get_my_profile(current_user)

        return jsonify({
            'success': True,
            'data': {
                'user': employee.user.to_dict(include_employee=True, mask_sensitive=False)
            }
        }), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get profile',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/profile', methods=['PUT'])
@jwt_required()
@employee_required
def update_my_profile():
    try:
        current_user = get_current_user()
        data = request.get_json()
        user = svc_update_my_profile(current_user, data)
        
        return jsonify({
            'success': True,
            'message': 'Profile updated successfully',
            'data': {
                'user': user.to_dict(include_employee=True)
            }
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to update profile',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/clock', methods=['POST'])
@jwt_required()
@employee_required
@limiter.limit("30 per minute")
def clock_in_out():
    try:
        current_user = get_current_user()
        data = request.get_json()
        action = data.get('action')
        
        if action not in ('in', 'out'):
            return jsonify({
                'success': False,
                'message': "Action must be 'in' or 'out'"
            }), 400

        result = svc_clock_in_out(current_user, action, data.get('notes', ''))
        
        cache_delete(f"employee:time_logs:{current_user['id']}")

        return jsonify({
            'success': True,
            'message': f'Clocked {action} successfully',
            'data': result
        }), 201

    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to clock in/out',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/time-logs', methods=['GET'])
@jwt_required()
@employee_required
def get_time_logs():
    try:
        current_user = get_current_user()

        cache_key = f"employee:time_logs:{current_user['id']}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        result = get_time_logs_query(current_user)

        cache_set(cache_key, {
            'success': True,
            'data': result
        }, REDIS_SHORT_TTL)

        return jsonify({
            'success': True,
            'data': result
        }), 200

    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get time logs',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/time-off', methods=['POST'])
@jwt_required()
@employee_required
@limiter.limit("20 per minute")
def request_time_off():
    try:
        current_user = get_current_user()
        data = request.get_json()
        
        time_off = svc_request_time_off(current_user, data)

        cache_delete_pattern(f"employee:time_off:{time_off.employee_id}:*")
        cache_delete_pattern('admin:time-off*')

        return jsonify({
            'success': True,
            'message': 'Time-off request submitted successfully',
            'data': {
                'time_off_request': time_off.to_dict()
            }
        }), 201

    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to submit time-off request',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/time-off', methods=['GET'])
@jwt_required()
@employee_required
def get_time_off_requests():
    try:
        current_user = get_current_user()

        cache_key = f"employee:time_off:{current_user['id']}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        requests = get_time_off_requests_query(current_user)

        result = {
            'success': True,
            'data': {
                'requests': [req.to_dict() for req in requests],
                'count': len(requests),
                'pending_count': sum(1 for r in requests if r.status == 'pending')
            }
        }

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get time-off requests',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/time-off-requests', methods=['GET'])
@jwt_required()
@admin_required
def get_admin_time_off_requests():
    try:
        current_user = get_current_user()

        requests = svc_get_pending_time_off_requests(current_user)

        result = {
            'success': True,
            'data': {
                'requests': requests,
                'count': len(requests),
            }
        }

        return jsonify(result), 200

    except PermissionError as e:
        return jsonify({'success': False, 'message': str(e)}), 403
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get pending time-off requests',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/admin/time-off-requests/<int:request_id>/decision', methods=['POST'])
@jwt_required()
@admin_required
@limiter.limit("20 per minute")
def decide_time_off_request(request_id):
    try:
        current_user = get_current_user()
        data = request.get_json()
        if not data or 'approved' not in data:
            return jsonify({'success': False, 'message': 'approved field is required'}), 400

        time_off = svc_decide_time_off_request(request_id, current_user, data)

        cache_delete_pattern('admin:time-off*')

        return jsonify({
            'success': True,
            'message': 'Time-off request approved' if data['approved'] else 'Time-off request rejected',
            'data': {'time_off_request': time_off}
        }), 200

    except PermissionError as e:
        return jsonify({'success': False, 'message': str(e)}), 403
    except ValueError as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': str(e)}), 400
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to process time-off request',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/issues', methods=['POST'])
@jwt_required()
@employee_required
@limiter.limit("20 per minute")
def report_issue():
    try:
        current_user = get_current_user()
        data = request.get_json()
        
        issue = svc_report_issue(current_user, data)
        
        cache_delete_pattern(f"employee:issues:{issue.employee_id}:*")

        return jsonify({
            'success': True,
            'message': 'Issue reported successfully',
            'data': {
                'issue': issue.to_dict()
            }
        }), 201
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to report issue',
            'error': 'An internal server error occurred.'
        }), 500


@employees_bp.route('/issues', methods=['GET'])
@jwt_required()
@employee_required
def get_issue_reports():
    try:
        current_user = get_current_user()

        cache_key = f"employee:issues:{current_user['id']}"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        issues = get_issue_reports_query(current_user)

        result = {
            'success': True,
            'data': {
                'issues': [issue.to_dict() for issue in issues],
                'count': len(issues),
                'open_count': sum(1 for i in issues if i.status in ('open', 'in-progress'))
            }
        }

        cache_set(cache_key, result, REDIS_SHORT_TTL)

        return jsonify(result), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get issues',
            'error': 'An internal server error occurred.'
        }), 500