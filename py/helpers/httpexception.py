DETAIL_VALIDATION_NOT_ACTIVE = "Validation not active"
DETAIL_INVALID_PARAMETER = "Invalid parameter"
DETAIL_PASSWORD_STRENGTH_ERROR = "Password strength error"
DETAIL_CANT_CHECK_VALIDITY = "Cannot check validity"
DETAIL_INVALID_EMAIL = "Email is invalid"
DETAIL_INVALID_STATUS = "Status is not valid"
DETAIL_NO_USERS_ADMIN = "No users administrator"
DETAIL_BAD_INSTANCE = "Bad instance"
DETAIL_BAD_SIGN_OR_EXP = "Bad signature or expired"
DETAIL_NO_RECIPIENT = "Users admin not found"
DETAIL_TEMPLATE_NOT_FOUND = "Template not found"
DETAIL_EMAIL_OWNED_BY_OTHER = "This email cannot be used in this context"
DETAIL_NAME_OWNED_BY_OTHER = "This name cannot be used in this context"
DETAIL_NOTHING_DONE = "Data were already in the required state"
DETAIL_EXTRACTION_IN_PROGRESS = "Archive extraction in progress, retry later"
DETAIL_IMPORT_IN_PROGRESS = "Import in progress from this folder, retry later"
DETAIL_EMPTY_ARCHIVE = "Archive is empty"
DETAIL_FILE_TYPE_NOT_ACCEPTED = "File type not accepted"
DETAIL_UNPACK_TOO_LARGE = "Archive is too large once unpacked"
DETAIL_UNPACK_TOO_MANY_ENTRIES = "Archive contains too many files"
DETAIL_UNPACK_TOO_DEEP = "Archives are nested too deeply"
DETAIL_UNPACK_NO_DISK_SPACE = "Not enough disk space on server to unpack the archive"
DETAIL_UNPACK_INTERRUPTED = "Server restarted during the extraction, please upload again"
DETAIL_UNPACK_PARTIAL = "Could not undo it, please check the folder and contact support"
DETAIL_SMTP_RECIPIENT_REFUSED = "SMTP -recipient refused"
DETAIL_SMTP_DATA_ERROR = "SMTP Data error"
DETAIL_SMTP_DISCONNECT_ERROR = "SMTP Server disconnection"
DETAIL_SMTP_CONNECT_ERROR = "SMTP Server connection error"
DETAIL_SMTP_RESPONSE_ERROR = "SMTP Server response error"
DETAIL_IMAP4_ERROR = "IMAP4 error"
DETAIL_UNKNOWN_ERROR = "Unknown error"
DETAIL_NOT_FOUND = "item not found"
# projects & collections
DETAIL_NODELETE_BELONGS_TO_COLLECTION = (
    "This project cannot be deleted as it belongs to one or more collections"
)
DETAIL_ONE_OR_MORE_PRIVATE = (
    "One or more  project in the collection has a private access"
)
DETAIL_EXPORT_PREVENTED = "Export operation prevented."
DETAIL_EXCLUSIVE_CREATOR_ASSOCIATE = "A user cannot be in both the “creator” and “associate” categories at the same time."
# unpack
DETAIL_CORRUPT_ARCHIVE = "Archive is corrupt"
DETAIL_ARCHIVE_MEMBER_REFUSED = "Archive contains a refused entry"
DETAIL_INVALID_LARGE_ZIP_FILE = "big zipfile not zip64 encoded"
DETAIL_FILE_PROTECTED = "directory or file is protected"
DETAIL_SSL_ERROR = "SSL ERROR"
DETAIL_SAME_NAME_IN_TRASH = (
    "same folder or file name already in trash. Please delete from trash and try again."
)
# openid
DETAIL_ALREADY_EXISTS = "Already exists"
DETAIL_OPENID_NOT_CONFIGURED = "OpenID provider not configured"
DETAIL_OPENID_PROVIDER_ERROR = "OpenID provider error"
DETAIL_OPENID_NO_USER_INFO = "OpenID provider returned no usable user information"
DETAIL_OPENID_EMAIL_NOT_VERIFIED = "The OpenID provider did not verify this email"
DETAIL_OPENID_ACCOUNT_NOT_ACTIVE = "This account is not active"
DETAIL_OPENID_ACCOUNT_INACTIVE = (
    "This account is not active yet. "
    "An administrator must validate it before you can log in."
)
DETAIL_OPENID_ACCOUNT_PENDING = (
    "This account is pending validation. "
    "Please follow the instructions sent by an administrator."
)
DETAIL_OPENID_ACCOUNT_BLOCKED = (
    "This account has been blocked. Please contact an administrator."
)
DETAIL_OPENID_LINK_REQUIRED = (
    "An account already exists with this email, it must be linked explicitly"
)
DETAIL_OPENID_AMBIGUOUS_EMAIL = "Several accounts exist with this email"
DETAIL_OPENID_IDENTITY_CONFLICT = (
    "This account is already linked to another OpenID identity"
)
