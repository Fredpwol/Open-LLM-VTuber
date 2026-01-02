import asyncio
import json
import traceback
import time
from typing import Callable, Dict, Any, List, Optional
from loguru import logger
from .live_interface import LivePlatformInterface
import base58
from collections import defaultdict, deque
import aiohttp
from aiohttp_socks import ProxyConnector
import socketio

DEX_TRENDING_URL = "https://api.dexscreener.com/token-boosts/top/v1"
DEX_TOKEN_INFO_URL = "https://api.dexscreener.com/tokens/v1/{chainId}/{tokenAddresses}"
PUMPPORTAL_WS = "wss://pumpportal.fun/api/data"
MORALIS_API_KEY = ""

def format_trending_tokens(tokens: list) -> str:
    """
    Format a list of trending token dicts into a readable string for AI/TTS.
    """
    lines = []
    for i, token in enumerate(tokens, 1):
        name = token.get("description", "").split("\n")[0] or "No description"
        url = token.get("url", "")
        address = token.get("tokenAddress", "")
        chain = token.get("chainId", "")
        total = token.get("totalAmount", "")
        # Try to get a Twitter or Website link
        twitter = ""
        website = ""
        for link in token.get("links", []):
            if link.get("type") == "twitter":
                twitter = link.get("url")
            if link.get("label", "").lower() == "website":
                website = link.get("url")
        # Compose summary
        summary = (
            f"{i}. {name}\n"
            f"   Chain: {chain}, Address: {address}\n"
            f"   Total Amount: {total}\n"
        )
        if website:
            summary += f"   Website: {website}\n"
        if twitter:
            summary += f"   Twitter: {twitter}\n"
        lines.append(summary)
    return "\n".join(lines)

class PumpFunLivePlatform(LivePlatformInterface):
    """
    Implementation of LivePlatformInterface for Pump.fun Live chat.
    Connects to pump.fun using Socket.IO and forwards messages to the VTuber.
    """
    def __init__(self, config):
        # super().__init__(config)
        self._sio: Optional[socketio.AsyncClient] = None
        self._connected = False
        self._running = False
        self._message_handlers: List[Callable[[Dict[str, Any]], None]] = []
        self.room_id = config.get("room_id", "")
        self.limit = config.get("limit", 20)
        self.last_timestamp = int(time.time() * 1000)
        self._message_queue = asyncio.Queue()

    @property
    def is_connected(self) -> bool:
        try:
            return self._connected and self._sio is not None and self._sio.connected
        except Exception:
            return False

    async def connect(self, proxy_url: str = "ws://localhost:12393/proxy-ws") -> bool:
        try:
            self._sio = socketio.AsyncClient()
            self._setup_socketio_handlers()
            
            await self._sio.connect(
                'wss://livechat.pump.fun',
                transports=['websocket'],
                socketio_path='/socket.io'
            )
            self._connected = True
            logger.info("Connected to Pump.fun Live via Socket.IO")
            return True
        except Exception as e:
            logger.error(f"Failed to connect to Pump.fun Live: {e}")
            return False

    async def disconnect(self) -> None:
        self._running = False
        if self._sio:
            try:
                await self._sio.disconnect()
            except Exception as e:
                logger.warning(f"Error while disconnecting Socket.IO: {e}")
        self._connected = False
        logger.info("Disconnected from Pump.fun Live")

    async def send_message(self, text: str) -> bool:
        logger.warning("Pump.fun Live platform doesn't support sending messages back to the live room")
        return False

    def _setup_socketio_handlers(self):
        """Setup Socket.IO event handlers"""
        @self._sio.event
        async def connect():
            logger.info("Socket.IO connected to Pump.fun Live")
            # Join the room
            if self.room_id:
                await self._sio.emit('joinRoom', {"roomId": self.room_id, "username": ""})
                logger.info(f"Joined room: {self.room_id}")
                
                # Request message history
                five_minutes_ago = int(time.time() * 1000) - 5 * 60 * 1000
                await self._sio.emit('getMessageHistory', {
                    "roomId": self.room_id,
                    "before": five_minutes_ago,
                    "limit": self.limit
                })
                logger.info("Requested message history")

        @self._sio.event
        async def connect_error(data):
            logger.error(f"Socket.IO connection failed: {data}")

        @self._sio.event
        async def disconnect():
            logger.info("Socket.IO disconnected from Pump.fun Live")
            self._connected = False

        @self._sio.event
        async def setCookie(data):
            logger.debug(f"Set cookie: {data}")

        @self._sio.event
        async def newMessage(data):
            logger.debug(f"Received new message: {data}")
            await self._process_message(data)

        @self._sio.event
        async def messages(data):
            logger.debug(f"Received messages: {data}")
            await self._process_messages(data)

        @self._sio.on('*')
        async def catch_all(event, data):
            logger.debug(f"Received event: {event}, Data: {data}")

    async def register_message_handler(self, handler: Callable[[Dict[str, Any]], None]) -> None:
        self._message_handlers.append(handler)
        logger.debug("Registered new message handler")

    async def _process_message(self, message_data: Dict[str, Any]) -> None:
        """Process a single new message"""
        try:
            text = message_data.get("message", "")
            username = message_data.get("username", "")
            
            if not text.strip():
                return
                
            # Process the message through spam filters
            processed_message = await self._filter_and_format_message(text, username)
            if processed_message:
                await self._message_queue.put(processed_message)
        except Exception as e:
            logger.error(f"Error processing message: {e}")

    async def _process_messages(self, messages_data: List[Dict[str, Any]]) -> None:
        """Process multiple messages from history"""
        try:
            if isinstance(messages_data, list):
                for message in messages_data:
                    await self._process_message(message)
        except Exception as e:
            logger.error(f"Error processing messages: {e}")

    async def _filter_and_format_message(self, text: str, username: str) -> Optional[str]:
        """Filter spam and format message for display"""
        # --- Solana address check (base58, 32-44+ chars, no 0/O/I/l) ---
        is_solana = False
        if 32 <= len(username) <= 44:
            try:
                base58.b58decode(username)
                is_solana = True
            except Exception:
                is_solana = False
        display_name = "viewer" if is_solana else username
        
        # --- Spam/Promotion/Unreadable filter ---
        if not text.strip():
            return None  # skip empty
        if sum(1 for c in text if ord(c) > 127) > len(text) // 2:
            return None
        promo_keywords = ["http://", "https://", "www.", "discord.gg", "join now", "pump.fun", "airdrop", "giveaway", "free", "win", "bonus", "referral", "invite", "promo", "shill", "follow", "subscribe", "telegram", "t.me", "$", "coin", "token", "project", "mint", "presale", "launch", "buy now", "buy", "sell", "exchange", "listing", "exchange", "binance", "okx", "bybit", "kucoin", "bitget", "gate.io"]
        lowered = text.lower()
        if any(kw in lowered for kw in promo_keywords):
            return None
        if len(set(text)) < 3 or len(text) < 3:
            return None
        if text.isupper() and len(text) > 6:
            return None
        emoji_count = sum(1 for c in text if ord(c) > 10000)
        if emoji_count > len(text) // 2:
            return None

        formatted_message = f"{display_name + ' (Viewer)' if not is_solana else display_name }: {text}"
        logger.info(f"Processed message: {formatted_message}")
        return formatted_message

    async def _send_to_proxy(self, text: str, priority=None) -> bool:
        try:
            message = {"type": "text-input", "text": text}
            await self._message_queue.put(message)
            logger.info(f"Queued message for VTuber: {text}")
            return True
        except Exception as e:
            logger.error(f"Error queuing message: {e}")
            return False

    async def _send_system_priority_message(self, text: str) -> bool:
        try:
            message = {"type": "system-priority-message", "text": text}
            await self._message_queue.put(message)
            logger.info(f"Queued system-priority-message for VTuber: {text}")
            return True
        except Exception as e:
            logger.error(f"Error queuing system-priority-message: {e}")
            return False

    async def start_receiving(self) -> None:
        """Start consuming messages from the message queue"""
        if not self.is_connected:
            logger.error("Cannot start receiving: Not connected to Pump.fun Live")
            return
        try:
            logger.info("Started consuming messages from queue")
            while self._running and self.is_connected:
                try:
                    # Wait for messages from the queue with a timeout
                    message = await asyncio.wait_for(self._message_queue.get(), timeout=1.0)
                    await self.handle_incoming_messages(message)
                except asyncio.TimeoutError:
                    # No message in queue, continue
                    continue
                except Exception as e:
                    logger.error(f"Error consuming message from queue: {e}")
                    await asyncio.sleep(1)
            logger.info("Stopped consuming messages from queue")
        except Exception as e:
            logger.error(f"Error in message consuming loop: {e}")

    async def handle_incoming_messages(self, message: Dict[str, Any]) -> None:
        for handler in self._message_handlers:
            try:
                await asyncio.to_thread(handler, message)
            except Exception as e:
                logger.error(f"Error in message handler: {e}")


    async def fetch_trending_tokens(self):
        async with aiohttp.ClientSession() as session:
            async with session.get(DEX_TRENDING_URL) as resp:
                data = await resp.json()
                return data

    async def fetch_token_info(self, chain_id, token_address):
        """
        Fetch token info using Moralis Solana token metadata API.
        https://docs.moralis.com/web3-data-api/solana/reference/get-token-metadata
        """
        MORALIS_API_URL = f"https://solana-gateway.moralis.io/token/mainnet/{token_address}/metadata"
        token_analytics = f'https://deep-index.moralis.io/api/v2.2/tokens/{token_address}/analytics?chain=solana'
        headers = {
            'X-API-KEY': MORALIS_API_KEY
            # Add your Moralis API key here if required, e.g. 'X-API-Key': 'YOUR_API_KEY'
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(MORALIS_API_URL, headers=headers) as resp:
                    token_metadata = await resp.json()
                async with session.get(token_analytics, headers=headers) as resp:
                    token_analytics = await resp.json()
                token_metadata["analytics"] = token_analytics
                return token_metadata
        except Exception as e:
            logger.error(f"Error fetching token info from Moralis: {e}")
            return None

    async def monitor_trending_tokens(self, interval=1500):
        while self._running:
            trending = await self.fetch_trending_tokens()
            # trending is expected to be a dict with a 'data' key containing the list
            tokens = trending.get('data', trending) if isinstance(trending, dict) else trending
            msg = f"[SYSTEM] Trending tokens:\n{format_trending_tokens(tokens)}"
            await self._send_system_priority_message(msg)
            await asyncio.sleep(interval)

    async def monitor_token_info(self, chain_id, token_address, interval=900):
        while self._running:
            info = await self.fetch_token_info(chain_id, token_address)
            msg = f"[SYSTEM] Token info for your token; feel free to comment about it {token_address}: {info}"
            await self._send_system_priority_message(msg)
            await asyncio.sleep(interval)

    async def listen_token_migration(self, token_address):
        try:
            import websockets
            async with websockets.connect(PUMPPORTAL_WS) as ws:
                payload = {"method": "subscribeMigration", "keys": [token_address]}
                await ws.send(json.dumps(payload))
                async for message in ws:
                    data = json.loads(message)
                    if data.get("method") == "subscribeMigration":
                        msg = f"[SYSTEM] Token migration event: {data}"
                        await self._send_system_priority_message(msg)
        except Exception as e:
            logger.error(f"Error in listen_token_migration: {e}")

    async def fetch_solana_market_data(self):
        """
        Fetch general market data for Solana ecosystem from CoinGecko.
        Returns a dict with market cap, volume, price, and 24h change.
        """
        COINGECKO_API = "https://api.coingecko.com/api/v3"
        try:
            async with aiohttp.ClientSession() as session:
                # Global market data
                async with session.get(f"{COINGECKO_API}/global") as resp:
                    data = await resp.json()
                # Solana-specific data
                async with session.get(f"{COINGECKO_API}/coins/solana") as sol_resp:
                    solana_data = await sol_resp.json()
                market_data = {
                    'total_market_cap_usd': data.get('data', {}).get('total_market_cap', {}).get('usd', 0),
                    'solana_price_usd': solana_data.get('market_data', {}).get('current_price', {}).get('usd', 0),
                    'solana_24h_volume_usd': solana_data.get('market_data', {}).get('total_volume', {}).get('usd', 0),
                    'solana_24h_change': solana_data.get('market_data', {}).get('price_change_percentage_24h', 0)
                }
                return market_data
        except Exception as e:
            logger.error(f"Error fetching Solana market data: {e}")
            return {}

    async def monitor_solana_market_data(self, interval=3600):
        """
        Periodically fetch Solana market data and send as a system-priority message every hour.
        """
        while self._running:
            data = await self.fetch_solana_market_data()
            if data:
                msg = (
                    f"[SYSTEM] Solana Market Update:\n"
                    f"- Total Crypto Market Cap: ${data['total_market_cap_usd']:,.2f}\n"
                    f"- Solana Price: ${data['solana_price_usd']:.2f}\n"
                    f"- Solana 24h Volume: ${data['solana_24h_volume_usd']:,.2f}\n"
                    f"- Solana 24h Price Change: {data['solana_24h_change']:.2f}%"
                )
                await self._send_system_priority_message(msg)
            await asyncio.sleep(interval)

    async def fetch_and_format_crypto_news(self, max_articles=3, max_desc_len=1000):
        """
        Fetch crypto news from Newsdata.io and format for system message.
        """
        NEWS_API_KEY = "pub_76f9497c847b4d46a7844ae27e2343d1"
        NEWS_API_URL = "https://newsdata.io/api/1/news"
        params = {
            "apikey": NEWS_API_KEY,
            "q": "crypto",
            "language": "en"
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(NEWS_API_URL, params=params) as resp:
                    data = await resp.json()
                    articles = data.get("results", [])[:max_articles]
                    formatted = []
                    for art in articles:
                        title = art.get("title", "No Title")
                        source = art.get("source_id", "Unknown Source")
                        date = art.get("pubDate", "")[:10]
                        desc = art.get("description", "") or art.get("content", "")
                        desc = (desc[:max_desc_len] + "...") if len(desc) > max_desc_len else desc
                        url = art.get("link", "")
                        formatted.append(
                            f"{title}\n{source} - {date}\n{desc}"
                        )
                    return "\n\n".join(formatted) if formatted else "No recent crypto news found."
        except Exception as e:
            logger.error(f"Error fetching crypto news: {e}")
            return "[SYSTEM] Error fetching crypto news."

    async def monitor_crypto_news(self, interval=3600):
        """
        Periodically fetch and send crypto news as a system-priority message every hour.
        """
        while self._running:
            news = await self.fetch_and_format_crypto_news()
            msg = f"[SYSTEM] Crypto News Update:\n{news}"
            await self._send_system_priority_message(msg)
            await asyncio.sleep(interval)

    async def run(self) -> None:
        try:
            self._running = True
            # --- Start background info tasks ---
            chain_id = "solana"  # Or get from config
            token_address = self.room_id
            asyncio.create_task(self.monitor_trending_tokens())
            asyncio.create_task(self.monitor_token_info(chain_id, token_address))
            asyncio.create_task(self.listen_token_migration(token_address))
            asyncio.create_task(self.monitor_solana_market_data())
            asyncio.create_task(self.monitor_crypto_news())
            
            # --- Main chat logic ---
            if not await self.connect():
                logger.error("Failed to connect to Pump.fun Live, exiting")
                return
                
            receive_task = asyncio.create_task(self.start_receiving())
            logger.info("Connected to Pump.fun Live (waiting for messages)")
            
            try:
                # Keep the connection alive and process messages
                while self._running and self.is_connected:
                    await asyncio.sleep(1)
            finally:
                if not receive_task.done():
                    receive_task.cancel()
                    try:
                        await receive_task
                    except asyncio.CancelledError:
                        pass
        except KeyboardInterrupt:
            logger.info("Received keyboard interrupt, shutting down")
        except Exception as e:
            logger.error(f"Error in Pump.fun Live run loop: {e}")
        finally:
            await self.disconnect() 
