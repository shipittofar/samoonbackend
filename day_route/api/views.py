from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from day_route import services
from day_route.api.serializers import RouteSerializer, route_out


class DayRouteView(APIView):
    """The signed-in customer's route copy for alerts: PUT on "start route"
    and on every change while on it; DELETE when they end it."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(request=RouteSerializer, responses={200: dict})
    def put(self, request):
        ser = RouteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        route = services.save_route(user=request.user, **ser.validated_data)
        return Response(route_out(route))

    @extend_schema(request=None, responses={204: None})
    def delete(self, request):
        services.end_route(user=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)
