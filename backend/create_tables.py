from db import Base, engine

Base.metadata.create_all(engine)
print("tables created")