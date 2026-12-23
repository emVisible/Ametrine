from functools import wraps


def use_vector_database(default_db="default"):
    def decorator(func):
        @wraps(func)
        async def wrapper(self, *args, **kwargs):
            database_name = kwargs.get("database_name", default_db)
            self.milvus_service.use_database(database_name)
            return await func(self, *args, **kwargs)

        return wrapper

    return decorator
