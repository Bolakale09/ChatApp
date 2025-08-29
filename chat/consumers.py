import base64
import json
from channels.generic.websocket import AsyncWebsocketConsumer
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from .models import Message, UserProfile
from channels.db import database_sync_to_async
from datetime import datetime


class ChatConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        try:
            # Check if user is authenticated
            if self.scope["user"].is_anonymous:
                await self.close()
                return

            self.user = self.scope.get("user", None)

            # Get the user's profile
            self.user_profile = await self.get_user_profile(self.user.id)

            # Room name uses the UserProfile ID, not the User ID
            self.room_name = f'chat_{self.user_profile.id}'

            # Join user's personal group for chat messages
            await self.channel_layer.group_add(self.room_name, self.channel_name)

            # Join presence group for status updates
            await self.channel_layer.group_add("presence", self.channel_name)

            # Set user online status
            await self.set_online_status(True)

            # Accept the connection
            await self.accept()

            # Send initial user list to the client
            await self.send_initial_user_list()

            # Broadcast status to all clients
            await self.broadcast_status()
        except Exception as e:
            print(f"Error in connect: {e}")
            await self.close()

    async def disconnect(self, close_code):
        try:
            # Leave chat group
            if hasattr(self, 'room_name'):
                await self.channel_layer.group_discard(
                    self.room_name,
                    self.channel_name
                )

            # Leave presence group and set offline status
            if hasattr(self, "user") and self.user and self.user.is_authenticated:
                await self.set_online_status(False)
                await self.channel_layer.group_discard("presence", self.channel_name)
                await self.broadcast_status()
        except Exception as e:
            print(f"Error in disconnect: {e}")

    async def receive(self, text_data):
        try:
            text_data_json = json.loads(text_data)
            message_type = text_data_json.get('type', 'chat_message')

            if message_type == 'chat_message':
                message = text_data_json.get('message', '')
                receiver_id = text_data_json.get('receiver_id', '')
                image_url = None

                if text_data_json.get('image_base64'):
                    # Decode base64 and save image
                    image_data = base64.b64decode(text_data_json['image_base64'])
                    image_file = ContentFile(image_data, name='image.jpg')
                    path = default_storage.save('media/images/image.jpg', image_file)
                    image_url = default_storage.url(path)

                if (not message and not image_url) or not receiver_id:
                    await self.send(text_data=json.dumps({
                        'type': 'error',
                        'error': 'Message or receiver_id missing'
                    }))
                    return

                # Save the message in the database
                saved_message = await self.save_message(message, image_url, receiver_id)

                # Format timestamp for frontend
                timestamp = saved_message.timestamp.strftime('%Y-%m-%dT%H:%M:%S.%fZ')

                # Get sender's user profile
                sender_profile_pic = await self.get_profile_picture_url(self.user_profile)

                # Send to receiver's group
                receiver_room = f'chat_{receiver_id}'
                await self.channel_layer.group_send(
                    receiver_room,
                    {
                        'type': 'chat_message',
                        'message': message,
                        'content': message,
                        'sender': self.user.username,
                        'sender_id': self.user_profile.id,
                        'receiver_id': receiver_id,
                        'sender_profile_picture': sender_profile_pic,
                        'timestamp': timestamp,
                        'image_url': image_url
                    }
                )

                # Echo back to sender
                await self.send(text_data=json.dumps({
                    'type': 'chat_message',
                    'message': message,
                    'content': message,
                    'sender': self.user.username,
                    'sender_id': self.user_profile.id,
                    'receiver_id': receiver_id,
                    'sender_profile_picture': sender_profile_pic,
                    'timestamp': timestamp,
                    'image_url': image_url
                }))
            elif message_type == 'ping':
                await self.send(text_data=json.dumps({'type': 'pong'}))
        except Exception as e:
            print(f"Error in receive: {e}")
            await self.send(text_data=json.dumps({
                'type': 'error',
                'error': str(e)
            }))

    async def chat_message(self, event):
        try:
            message_data = {
                'type': 'chat_message',
                'message': event.get('message', ''),
                'content': event.get('content', event.get('message', '')),
                'sender': event['sender'],
                'sender_id': event['sender_id'],
                'receiver_id': event.get('receiver_id'),
                'sender_profile_picture': event.get('sender_profile_picture', '/static/images/profile-icon.png'),
                'timestamp': event.get('timestamp', datetime.now().isoformat())
            }
            if 'image_url' in event:
                message_data['image_url'] = event['image_url']

            await self.send(text_data=json.dumps(message_data))
        except Exception as e:
            print(f"Error in chat_message: {e}")
            await self.send(text_data=json.dumps({
                'type': 'error',
                'error': f"Failed to process message: {str(e)}"
            }))

    async def status_update(self, event):
        try:
            await self.send(text_data=json.dumps({
                'type': 'status_update',
                'users': event['users']
            }))
        except Exception as e:
            print(f"Error in status_update: {e}")
            await self.send(text_data=json.dumps({
                'type': 'error',
                'error': f"Failed to update status: {str(e)}"
            }))

    @database_sync_to_async
    def get_user_profile(self, user_id):
        try:
            user = User.objects.get(id=user_id)
            profile, created = UserProfile.objects.get_or_create(user=user)
            return profile
        except Exception as e:
            print(f"Error in get_user_profile: {e}")
            return None

    @database_sync_to_async
    def save_message(self, message, image_url, receiver_id):
        try:
            receiver_profile = UserProfile.objects.get(id=receiver_id)
            sender_profile = self.user_profile
            return Message.objects.create(
                sender=sender_profile,
                receiver=receiver_profile,
                content=message,
                image_url=image_url
            )
        except UserProfile.DoesNotExist:
            print(f"Receiver with ID {receiver_id} does not exist")
        except Exception as e:
            print(f"Error saving message: {e}")

    @database_sync_to_async
    def get_profile_picture_url(self, user_profile):
        try:
            if user_profile and user_profile.profile_picture:
                return user_profile.profile_picture.url
        except Exception as e:
            print(f"Error getting profile picture: {e}")
        return '/static/images/profile-icon.png'

    @database_sync_to_async
    def set_online_status(self, is_online):
        try:
            self.user_profile.is_online = is_online
            self.user_profile.save()
        except Exception as e:
            print(f"Error setting online status: {e}")

    async def broadcast_status(self):
        try:
            users = await self.get_all_users()
            await self.channel_layer.group_send(
                "presence",
                {
                    "type": "status_update",
                    "users": users,
                }
            )
        except Exception as e:
            print(f"Error broadcasting status: {e}")

    async def send_initial_user_list(self):
        try:
            users = await self.get_all_users()
            await self.send(text_data=json.dumps({
                "type": "status_update",
                "users": users,
            }))
        except Exception as e:
            print(f"Error sending initial user list: {e}")

    @database_sync_to_async
    def get_all_users(self):
        try:
            profiles = UserProfile.objects.exclude(user=self.user).select_related('user')
            return [
                {
                    "id": profile.id,
                    "username": profile.user.username,
                    "is_online": profile.is_online,
                    "profile_picture": profile.profile_picture.url if profile.profile_picture else '/static/images/profile-icon.png'
                }
                for profile in profiles
            ]
        except Exception as e:
            print(f"Error fetching users: {e}")
            return []
