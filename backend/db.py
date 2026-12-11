import os

from pymongo import MongoClient

mongo_client = MongoClient(os.environ["MONGODB_URI"], timeoutMS=3000)
database = mongo_client[os.environ["MONGODB_DB"]]