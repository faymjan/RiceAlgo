import file_utils
import processing
import rx_service
from config import APP_LOGGER_NAMESPACE


def test_logger_namespaces_are_under_app_logger_namespace():
    assert file_utils.LOGGER.name == f'{APP_LOGGER_NAMESPACE}.file_utils'
    assert processing.logger.name == f'{APP_LOGGER_NAMESPACE}.processing'
    assert rx_service.logger.name == f'{APP_LOGGER_NAMESPACE}.rx_service'

