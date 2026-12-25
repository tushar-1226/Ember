from database import SessionLocal, AmbientEvent
import tenancy

tenancy.set_system()
db = SessionLocal()
db.query(AmbientEvent).delete()
db.commit()
print("Cleared")
